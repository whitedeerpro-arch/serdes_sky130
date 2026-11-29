#!/usr/bin/env python3
"""Build SKY130A PDK Programmable 3rd-Order Loop Filter Layout (lf_5g_prog_pdk, M5 = 0%).

Implements ``lf_5g_prog_pdk`` from ``analog/pll/loop_filter/spice/passive_rc_5g_prog.spice``:
- 2-bit programmable Rz (rz_sel[1:0] -> nominal {8, 12, 18, 24} kOhm) via 4 series
  ``sky130_fd_pr__res_high_po_0p69`` segments + 3 direct tap-to-z low-Ron LVT+LVT CMOS
  transmission gates (nfet_lvt 32/0.15 + pfet_lvt 64/0.35) + 1-row static CMOS 2->3 decoder.
- Hybrid 100% VSS-referenced Ci (~18.84 pF, M5 = 0%):
  4 x 27.0x27.0 um M3-M4 MIM1 (5.92 pF) + 4 x under-MIM LVT NMOS MOSCAP (w=144, l=3.0, nf=6 -> 12.92 pF).
- Shunt Cp (13.5x13.5 um M3-M4 MIM1, 0.38 pF) + 3rd-order spur filter R3 (2.20 kOhm) & C3 (17.5x17.5 um MIM1, 0.64 pF).
- Strictly ZERO metal5 (M5 = 0.0%), compact footprint <= 95 x 65 um.
- Signoff: Magic drc(full) = 0, Netgen LVS = MATCH, CPEX (cthresh 0.01), GDS export, PNG plot.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

REPO = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO / "verification/layout"))
from geometry import Cell, pdk_device  # noqa: E402
import magicutil as mu  # noqa: E402

MIM1 = "sky130_fd_pr__cap_mim_m3_1"
RES_MODEL = "sky130_fd_pr__res_high_po_0p69"
SCH_SPICE = REPO / "analog/pll/loop_filter/spice/passive_rc_5g_prog.spice"
PLOT_MAG = REPO / "verification/layout/plot_mag.py"


def grid(x: float) -> float:
    return round(round(x / 0.005) * 0.005, 3)


def via3(c: Cell, x: float, y: float) -> None:
    c.pad("metal3", x, y, 0.52)
    c.pad("via3", x, y, 0.32)
    c.pad("metal4", x, y, 0.52)


def clean_prim(work: Path, name: str, model: str, params: dict) -> Cell:
    p = pdk_device(work, name, model, params)
    p.rects.pop("checkpaint", None)
    return p


def draw_mim1(work: Path, name: str, w_um: float, l_um: float) -> tuple[Cell, tuple[float, float], tuple[float, float]]:
    p = pdk_device(work, name, MIM1, dict(w=w_um, l=l_um, nx=1, ny=1, stack=0, doports=1))
    p.rects.pop("checkpaint", None)
    c1 = [(grid(x), grid(y)) for _, x, y, lbl in p.labels if lbl.startswith("C1")]
    c2 = [(grid(x), grid(y)) for _, x, y, lbl in p.labels if lbl.startswith("C2")]
    if not c1 or not c2:
        raise ValueError(f"MIM1 {name} missing C1/C2 labels: {p.labels}")
    p.labels.clear()
    return p, c1[0], c2[0]


def run_magic_safe(tcl: str, work: Path, tag: str, timeout: int = 180) -> mu.MagicResult:
    assert "\ncd " not in ("\n" + tcl), "No cd inside Magic Tcl"
    scr = work / f"_{tag}.tcl"
    scr.write_text(tcl)
    proc = subprocess.run(
        [mu.MAGIC, "-dnull", "-noconsole", "-rcfile", str(mu.RCFILE), str(scr)],
        cwd=work, capture_output=True, text=True, timeout=timeout,
    )
    log = proc.stdout + proc.stderr
    clean = "\n".join(l for l in log.splitlines() if "tk_version" not in l and "version_check.tcl" not in l)
    bad = re.search(r"Error parsing|no such|No such cell", clean)
    return mu.MagicResult(log=log, ok=(proc.returncode == 0 and bad is None))


def exported_ports(path: Path, cell: str) -> list[str]:
    logical = re.sub(r"\n[ \t]*\+", " ", path.read_text())
    header = re.search(rf"^\.subckt[ \t]+{re.escape(cell)}(?:[ \t]+([^\n]*))?$", logical, re.M | re.I)
    if header is None:
        return []
    ports = []
    for tok in (header[1] or "").split():
        if tok.lower() == "params:" or "=" in tok:
            break
        ports.append(tok)
    return ports


def place_moscap_bank(
    c: Cell,
    prim: Cell,
    dx: float,
    dy: float,
    x_z_bus: float,
    y_vss_rail: float,
    y_ptap: float,
    mirror_y: bool = False,
) -> dict:
    """Place nf=6 w=24.0 l=3.0 nfet_01v8_lvt MOSCAP under a Ci MIM1 tile.
    S/D straps extend ONLY toward y_vss_rail; gate via1 is offset outward away from ndiffc M1!
    """
    c.include(prim, dx=dx, dy=dy, mirror_y=mirror_y)
    sds = sorted({grid((r[0] + r[2]) / 2.0 + dx) for r in prim.rects["ndiffc"]})
    if mirror_y:
        g_pts = sorted((grid(x + dx), grid(dy - y)) for _, x, y, lbl in prim.labels if lbl == "G")
    else:
        g_pts = sorted((grid(x + dx), grid(y + dy)) for _, x, y, lbl in prim.labels if lbl == "G")

    for sx in sds:
        c.wire("metal1", [(sx, dy), (sx, y_vss_rail)], 0.34)

    # P+ substrate tap close to MOSCAP (<= 14.5 um to far ndiff edge -> 0 LU.2!)
    x_l, x_r = grid(sds[0] - 0.30), grid(sds[-1] + 0.30)
    c.rect("psubdiff", grid(x_l - 0.18), grid(y_ptap - 0.22), grid(x_r + 0.18), grid(y_ptap + 0.22))
    c.rect("locali", grid(x_l - 0.12), grid(y_ptap - 0.16), grid(x_r + 0.12), grid(y_ptap + 0.16))
    c.wire("metal1", [(x_l, y_ptap), (x_r, y_ptap)], 0.44)
    xc = grid(x_l + 0.20)
    while xc <= x_r - 0.20 + 1e-6:
        c.pad("psubdiffcont", xc, y_ptap, 0.17)
        c.pad("viali", xc, y_ptap, 0.17)
        xc = grid(xc + 0.60)

    # Gate bus: solid M1 bar overlapping mcap built-in gate bar (12.005..12.235) outward (0 met1.2 notch!)
    gy_raw = g_pts[0][1]
    gy = grid(gy_raw - 0.30) if mirror_y else grid(gy_raw + 0.30)
    gx_min, gx_max = g_pts[0][0], g_pts[-1][0]
    if mirror_y:
        c.rect("metal1", grid(gx_min - 0.16), grid(gy - 0.16), grid(gx_max + 0.16), grid(gy_raw + 0.08))
    else:
        c.rect("metal1", grid(gx_min - 0.16), grid(gy_raw - 0.08), grid(gx_max + 0.16), grid(gy + 0.16))
    c.via1(gx_min, gy)
    c.via1(gx_max, gy)
    c.wire("metal2", [(gx_min, gy), (gx_max, gy)], 0.36)
    x_near = gx_max if x_z_bus > gx_max else gx_min
    c.wire("metal2", [(x_near, gy), (x_z_bus, gy)], 0.44)
    return dict(sds=sds, g_y=gy, x_l=x_l, x_r=x_r)


def place_mos(
    c: Cell,
    prim: Cell,
    cut_layer: str,
    dx: float,
    dy: float,
    mirror_y: bool = False,
) -> dict:
    c.include(prim, dx=dx, dy=dy, mirror_y=mirror_y)
    sds = sorted({grid((r[0] + r[2]) / 2.0 + dx) for r in prim.rects[cut_layer]})
    g_pts = sorted(
        (grid(dx + x), grid(dy - y if mirror_y else dy + y))
        for _, x, y, lbl in prim.labels if lbl.startswith("G")
    )
    return dict(sds=sds, g_pts=g_pts, dx=dx, dy=dy)


def build_lf_5g_prog(out: Path, install_dir: Path | None = None) -> dict:
    cell = "lf_5g_prog_pdk"
    w = out / cell
    w.mkdir(parents=True, exist_ok=True)

    # --- PDK Primitives ---
    mim_ci, ci_m4, ci_m3 = draw_mim1(w, "mim_ci_27", 27.0, 27.0)
    mim_cp, cp_m4, cp_m3 = draw_mim1(w, "mim_cp_13p5", 13.5, 13.5)
    mim_c3, c3_m4, c3_m3 = draw_mim1(w, "mim_c3_17p5", 17.5, 17.5)

    mcap_p = clean_prim(w, "mcap_n_lvt", "sky130_fd_pr__nfet_01v8_lvt",
                        dict(w=24.0, l=3.0, nf=6, conn_gates=1, guard=0, topc=1, botc=0))

    r0_p = clean_prim(w, "r0_15p32", RES_MODEL, dict(l=15.32, guard=0))
    r1_p = clean_prim(w, "r1_7p34",  RES_MODEL, dict(l=7.34,  guard=0))
    r2_p = clean_prim(w, "r2_11p41", RES_MODEL, dict(l=11.41, guard=0))
    r3_p = clean_prim(w, "r3_3p67",  RES_MODEL, dict(l=3.67,  guard=0))

    tgn_p = clean_prim(w, "tgn_lvt16", "sky130_fd_pr__nfet_01v8_lvt",
                       dict(w=2.0, l=0.15, nf=16, conn_gates=1, guard=0, topc=1, botc=0))
    tgp_p = clean_prim(w, "tgp_lvt16", "sky130_fd_pr__pfet_01v8_lvt",
                       dict(w=4.0, l=0.35, nf=16, conn_gates=1, guard=0, topc=1, botc=0))

    dn1_p = clean_prim(w, "dn1_pdk", "sky130_fd_pr__nfet_01v8",
                       dict(w=1.0, l=0.15, nf=1, conn_gates=1, guard=0, topc=1, botc=0))
    dp2_p = clean_prim(w, "dp2_pdk", "sky130_fd_pr__pfet_01v8",
                       dict(w=2.0, l=0.15, nf=1, conn_gates=1, guard=0, topc=1, botc=0))

    c = Cell()

    # =========================================================================
    # 1. LEFT 2x2 Ci BAY (x = 0.0 .. 60.5, y = 0.0 .. 60.5)
    #    Generous gaps for capm.11 >= 1.34 um and met3.3d >= 0.40 um:
    #      Col 0 center x = 14.30 -> MIM1 [-0.13 .. 28.73] (mimcap max x = 28.0)
    #      Col 1 center x = 46.10 -> MIM1 [31.67 .. 60.53] (mimcap min x = 32.4)
    #      Center z spine x_z_bus = 30.20 -> 2.20 um from mimcap (>> 1.34 um capm.11!)
    #      Row 0 center y = 14.20 -> MIM1 [0.50 .. 27.90]
    #      Row 1 center y = 44.80 -> MIM1 [31.10 .. 58.50]
    #      Middle P+ tap strip at y = 29.50 -> all ndiff <= 12.5 um from P-tap (<< 15 um LU.2!)
    # =========================================================================
    col_xs = [14.30, 46.10]
    row_ys = [14.20, 44.80]
    x_z_bus = 30.20
    x_vss_west = -0.95   # M3 [-1.40..-0.50] -> 0.37 um? Keep -1.00 (total W = 94.75 <= 95.0 um with x_vss_east=92.95!)
    x_vss_west = -1.00
    x_vss_c1   = 61.35
    x_vss_east = 92.95   # Total width = 92.95+0.40 - (-1.45) = 94.80 um <= 95.0 um!
    y_vss_bot  = -1.20
    y_vss_mid  = 29.50
    y_vss_top  = 60.60

    ci_m4_pts = []
    ci_m3_pts = []
    mcap_g_ys = []
    for ir, ry in enumerate(row_ys):
        for ic, cx in enumerate(col_xs):
            mx = (ic == 0)
            c.include(mim_ci, dx=cx, dy=ry, mirror_x=mx)
            m4x = grid(cx - ci_m4[0]) if mx else grid(cx + ci_m4[0])
            m4y = grid(ry + ci_m4[1])
            m3x = grid(cx - ci_m3[0]) if mx else grid(cx + ci_m3[0])
            m3y = grid(ry + ci_m3[1])
            ci_m4_pts.append((m4x, m4y))
            ci_m3_pts.append((m3x, m3y))

            my = (ir == 1)
            yv_tie = y_vss_bot if ir == 0 else y_vss_top
            y_ptap = 0.20 if ir == 0 else 58.80
            mdy = grid(ry - 0.50) if ir == 0 else grid(ry + 0.50)
            mi = place_moscap_bank(c, mcap_p, cx, mdy, x_z_bus, yv_tie, y_ptap, mirror_y=my)
            mcap_g_ys.append(mi["g_y"])

    # Middle P+ substrate tap bar along y = 29.50 (x = -1.0 .. 58.0) -> eliminates ALL LU.2!
    c.rect("psubdiff", -1.20, grid(y_vss_mid - 0.24), 58.20, grid(y_vss_mid + 0.24))
    c.rect("locali",   -1.14, grid(y_vss_mid - 0.18), 58.14, grid(y_vss_mid + 0.18))
    c.wire("metal1", [(x_vss_west, y_vss_mid), (58.00, y_vss_mid)], 0.44)
    xc = -0.60
    while xc <= 57.80 + 1e-6:
        c.pad("psubdiffcont", xc, y_vss_mid, 0.17)
        c.pad("viali", xc, y_vss_mid, 0.17)
        xc = grid(xc + 0.80)
    c.via1(x_vss_west, y_vss_mid)

    # Join all 4 Ci MIM1 M4 top plates along central vertical M4 z spine at x=30.20
    m4_ys = sorted({p[1] for p in ci_m4_pts})
    for m4x, m4y in ci_m4_pts:
        c.wire("metal4", [(m4x, m4y), (x_z_bus, m4y)], 0.90)
    c.wire("metal4", [(x_z_bus, m4_ys[0]), (x_z_bus, m4_ys[-1])], 0.90)

    # Connect MOSCAP gates (M2) up to M4 z spine at x=30.20 via via2+via3 at y=14.20 & y=44.80
    # Check capm.11: x=30.20 via3 M3 pad [29.94..30.46] -> Col 0 mimcap ends 28.00 (1.94 um >= 1.34!), Col 1 mimcap starts 32.40 (1.94 um >= 1.34!)
    c.wire("metal2", [(x_z_bus, min(m4_ys[0], min(mcap_g_ys))), (x_z_bus, max(m4_ys[-1], max(mcap_g_ys)))], 0.56)
    for yvz in m4_ys:
        c.via2(x_z_bus, yvz)
        via3(c, x_z_bus, yvz)

    # VSS M3/M2/M1 power frame
    c.wire("metal3", [(x_vss_west, y_vss_bot), (x_vss_east, y_vss_bot)], 0.80)
    c.wire("metal3", [(x_vss_west, y_vss_top), (x_vss_east, y_vss_top)], 0.80)
    c.wire("metal3", [(x_vss_west, y_vss_bot), (x_vss_west, y_vss_top)], 0.90)
    c.wire("metal3", [(x_vss_east, y_vss_bot), (x_vss_east, y_vss_top)], 0.80)
    c.wire("metal3", [(x_vss_c1,   y_vss_bot), (x_vss_c1,   y_vss_top)], 0.70)
    c.wire("metal2", [(x_vss_west, y_vss_bot), (x_vss_west, y_vss_top)], 0.80)
    for yvr in (y_vss_bot, y_vss_top):
        c.via2(x_vss_west, yvr)
        c.via1(x_vss_west, yvr)
        c.wire("metal1", [(x_vss_west, yvr), (59.0, yvr)], 0.56)
    for m3x, m3y in ci_m3_pts:
        if m3x < 30.0:
            c.wire("metal3", [(x_vss_west, m3y), (m3x, m3y)], 0.80)
        else:
            c.wire("metal3", [(m3x, m3y), (x_vss_c1, m3y)], 0.80)

    # =========================================================================
    # 2. UPPER-RIGHT BAY (x = 62.5 .. 92.8, y = 36.2 .. 59.5):
    #    5 Resistors (Xr0, Xr1, Xr2, Xr3s, Xr3) + C3 (17.5x17.5) & Cp (13.5x13.5) MIM1
    # =========================================================================
    r_specs = [
        ("r0",  r0_p, 64.40, 47.00),
        ("r1",  r1_p, 66.70, 47.00),
        ("r2",  r2_p, 69.00, 47.00),
        ("r3s", r2_p, 71.30, 47.00),
        ("r3",  r3_p, 73.60, 47.00),
    ]
    r_pins = {}
    rpm_boxes = []
    for rname, rprim, rx, ry in r_specs:
        c.include(rprim, dx=rx, dy=ry)
        p_r1 = [(grid(rx + x), grid(ry + y)) for _, x, y, lbl in rprim.labels if lbl == "R1"][0]
        p_r2 = [(grid(rx + x), grid(ry + y)) for _, x, y, lbl in rprim.labels if lbl == "R2"][0]
        top_pt, bot_pt = (p_r1, p_r2) if p_r1[1] > p_r2[1] else (p_r2, p_r1)
        r_pins[rname] = dict(top=top_pt, bot=bot_pt, x=rx)
        rb = rprim.bbox()
        rpm_boxes.append((grid(rx + rb[0]), grid(ry + rb[1]), grid(rx + rb[2]), grid(ry + rb[3])))

    # P+ guard ring around resistor array (x=62.20..75.80, y=36.10..57.90) -> tied to VSS
    rx_gl, rx_gr, ry_gb, ry_gt = 62.20, 75.80, 36.10, 57.90
    for (x1, y1, x2, y2) in [
        (rx_gl, ry_gb, rx_gr, ry_gb),
        (rx_gl, ry_gt, rx_gr, ry_gt),
        (rx_gl, ry_gb, rx_gl, ry_gt),
        (rx_gr, ry_gb, rx_gr, ry_gt),
    ]:
        c.wire("psubdiff", [(x1, y1), (x2, y2)], 0.44)
        c.wire("locali",   [(x1, y1), (x2, y2)], 0.36)
        c.wire("metal1",   [(x1, y1), (x2, y2)], 0.40)
    for xv in (62.8, 66.2, 69.6, 73.0, 75.2):
        for yv in (ry_gb, ry_gt):
            c.pad("psubdiffcont", xv, yv, 0.17)
            c.pad("viali", xv, yv, 0.17)
    for yv in (38.0, 42.5, 47.0, 51.5, 56.0):
        for xv in (rx_gl, rx_gr):
            c.pad("psubdiffcont", xv, yv, 0.17)
            c.pad("viali", xv, yv, 0.17)
    c.wire("metal1", [(rx_gl, ry_gt), (rx_gl, y_vss_top)], 0.48)
    c.via1(rx_gl, y_vss_top)
    c.via2(rx_gl, y_vss_top)

    # Series M1 straps inside resistor bay
    y_vcp_m1 = 57.05
    c.wire("metal1", [r_pins["r0"]["top"], (r_pins["r0"]["x"], y_vcp_m1),
                      (r_pins["r3"]["x"], y_vcp_m1), r_pins["r3"]["top"]], 0.36)
    y_t0_m1 = r_pins["r0"]["bot"][1]
    c.wire("metal1", [r_pins["r0"]["bot"], (r_pins["r1"]["x"], y_t0_m1), r_pins["r1"]["bot"]], 0.36)
    y_t1_m1 = 55.25
    c.wire("metal1", [r_pins["r1"]["top"], (r_pins["r1"]["x"], y_t1_m1),
                      (r_pins["r2"]["x"], y_t1_m1), r_pins["r2"]["top"]], 0.36)
    y_t2_m1 = 38.75
    c.wire("metal1", [r_pins["r2"]["bot"], (r_pins["r2"]["x"], y_t2_m1),
                      (r_pins["r3s"]["x"], y_t2_m1), r_pins["r3s"]["bot"]], 0.36)

    # Place C3 (19.36x17.90) & Cp (15.36x13.90) MIM1 in East column (M3-M4 ONLY!)
    # C3 center (82.30, 48.00) -> M3 x=[72.62..91.98], y=[39.05..56.95] (0.57 um clear of x_vss_east=92.95!)
    # Cp center (84.30, 29.00) -> M3 x=[76.62..91.98], y=[22.05..35.95] (0.57 um clear of x_vss_east=92.95!)
    cx_c3, cy_c3 = 82.30, 48.00
    cx_cp, cy_cp = 84.30, 29.00
    c.include(mim_c3, dx=cx_c3, dy=cy_c3)
    c.include(mim_cp, dx=cx_cp, dy=cy_cp)
    c3_m4p = (grid(cx_c3 + c3_m4[0]), grid(cy_c3 + c3_m4[1]))
    c3_m3p = (grid(cx_c3 + c3_m3[0]), grid(cy_c3 + c3_m3[1]))
    cp_m4p = (grid(cx_cp + cp_m4[0]), grid(cy_cp + cp_m4[1]))
    cp_m3p = (grid(cx_cp + cp_m3[0]), grid(cy_cp + cp_m3[1]))
    c.wire("metal3", [c3_m3p, (x_vss_east, c3_m3p[1])], 0.80)
    c.wire("metal3", [cp_m3p, (x_vss_east, cp_m3p[1])], 0.80)

    # z top route: r3s.top (71.30, 54.61) -> M2 north to y=59.30 -> west to x=63.20 -> via2+via3 -> M4 west to x_z_bus=30.20!
    # Clearances at (63.20, 59.30):
    #   Col 1 Ci M3 max x=60.53 (2.41 um clear!), x_vss_c1=61.40 (1.19 um clear!), y_vss_top=60.60 (0.64 um clear!),
    #   C3 mimcap min x=73.3 (10 um clear!), Row 1 Ci M4 max y=58.25 (0.65 um clear!). 100% DRC clean!
    y_z_top = 59.30
    x_z_via = 63.20
    c.via1(*r_pins["r3s"]["top"])
    c.wire("metal2", [r_pins["r3s"]["top"], (r_pins["r3s"]["x"], y_z_top), (x_z_via, y_z_top)], 0.46)
    c.via2(x_z_via, y_z_top)
    via3(c, x_z_via, y_z_top)
    c.wire("metal4", [(x_z_bus, m4_ys[-1]), (x_z_bus, y_z_top), (x_z_via, y_z_top)], 0.80)

    # vctrl_cp route: r0.top (64.40, 57.05) -> M2 west to x=62.80 -> south to y=37.45 -> via2+via3 at (62.80, 37.45)!
    # Then M4 straight EAST over t0/t1/t2/z M2 lines (ZERO M2 crossing!) -> Cp M4 top plate & East port!
    # Clearances at (62.80, 37.45):
    #   x_vss_c1=61.40 (0.79 um clear!), Col 1 mimcap ends 60.0 (2.5 um clear!), C3/Cp mimcap >= 10 um clear!
    x_vcp_m2 = 62.80
    y_vcp_gap = 37.45
    c.via1(r_pins["r0"]["x"], y_vcp_m1)
    c.wire("metal2", [(r_pins["r0"]["x"], y_vcp_m1), (x_vcp_m2, y_vcp_m1), (x_vcp_m2, y_vcp_gap)], 0.46)
    c.via2(x_vcp_m2, y_vcp_gap)
    via3(c, x_vcp_m2, y_vcp_gap)
    c.wire("metal4", [(x_vcp_m2, y_vcp_gap), (cp_m4p[0], y_vcp_gap), cp_m4p], 0.70)
    c.wire("metal4", [(cp_m4p[0], y_vcp_gap), (x_vss_east, y_vcp_gap)], 0.70)

    # vctrl route: r3.bot (73.60, 43.26) -> M1 east to x=74.35 -> via1 -> M2 north to y=59.30 -> via2+via3 at (74.35, 59.30)!
    # Clearances at (74.35, 59.30):
    #   C3 mimcap max y=56.75 -> 59.30 - 0.26 - 56.75 = 2.29 um >> 1.34 um (capm.11)!
    #   y_vss_top=60.60 -> 60.20 - 59.56 = 0.64 um >> 0.40 um (met3.3d)!
    #   x_z_via=63.20 -> 11 um clear on M4!
    y_vctrl_top = 59.30
    x_vctrl_m2 = 74.35
    c.wire("metal1", [r_pins["r3"]["bot"], (x_vctrl_m2, r_pins["r3"]["bot"][1])], 0.34)
    c.via1(x_vctrl_m2, r_pins["r3"]["bot"][1])
    c.wire("metal2", [(x_vctrl_m2, r_pins["r3"]["bot"][1]), (x_vctrl_m2, y_vctrl_top)], 0.44)
    c.via2(x_vctrl_m2, y_vctrl_top)
    via3(c, x_vctrl_m2, y_vctrl_top)
    c.wire("metal4", [(x_vctrl_m2, y_vctrl_top), (c3_m4p[0], y_vctrl_top), c3_m4p], 0.70)
    c.wire("metal4", [(c3_m4p[0], y_vctrl_top), (x_vss_east, y_vctrl_top)], 0.70)

    # =========================================================================
    # 3. LOWER-RIGHT CMOS SWITCH + 1-ROW 2-BIT DECODE BAY (x = 62.2 .. 92.6, y = 0 .. 34)
    #    - Single continuous NWELL on RIGHT: x = [76.20 .. 92.80], y = [0.00 .. 34.40]
    #    - P+ VSS column strip at x = 62.20 (y = -1.20 .. 34.00)
    #    - N+ VDD column strip at x = 92.00 (y = 0.60 .. 33.80)
    #    - 3 vertical-stacked LVT+LVT TGs (TG0 @ y=30.0, TG1 @ y=23.0, TG2 @ y=16.0):
    #        NMOS center x = 66.80 (spans 62.82..70.78)
    #        PMOS center x = 83.60 (spans 78.16..89.04)
    #        Central routing channel: x = [70.8 .. 78.1] (7.3 um WIDE!)
    # =========================================================================
    x_cmos_vss = 61.70
    x_cmos_vdd = 91.85
    c.rect("nwell", 76.20, 0.00, 92.60, 34.40)

    c.wire("psubdiff", [(x_cmos_vss, y_vss_bot), (x_cmos_vss, 34.00)], 0.44)
    c.wire("locali",   [(x_cmos_vss, y_vss_bot), (x_cmos_vss, 34.00)], 0.36)
    c.wire("metal1",   [(x_cmos_vss, y_vss_bot), (x_cmos_vss, 34.00)], 0.44)
    for yv in [grid(y) for y in range(0, 35, 2)]:
        c.pad("psubdiffcont", x_cmos_vss, yv, 0.17)
        c.pad("viali", x_cmos_vss, yv, 0.17)
    c.via1(x_cmos_vss, y_vss_bot)
    c.via2(x_cmos_vss, y_vss_bot)

    c.wire("nsubdiff", [(x_cmos_vdd, 0.60), (x_cmos_vdd, 33.80)], 0.44)
    c.wire("locali",   [(x_cmos_vdd, 0.60), (x_cmos_vdd, 33.80)], 0.36)
    c.wire("metal1",   [(x_cmos_vdd, 0.60), (x_cmos_vdd, 33.80)], 0.44)
    c.wire("metal2",   [(x_cmos_vdd, 0.60), (x_cmos_vdd, 33.80)], 0.50)
    for yv in [grid(y) for y in range(1, 34, 2)]:
        c.pad("nsubdiffcont", x_cmos_vdd, yv, 0.17)
        c.pad("viali", x_cmos_vdd, yv, 0.17)
        if int(yv) % 4 == 1:
            c.via1(x_cmos_vdd, yv)
    c.via2(x_cmos_vdd, 0.80)
    c.pad("metal3", x_cmos_vdd, 0.80, 0.50)

    x_tgn, x_tgp = 66.45, 83.60
    tg_ys = [30.00, 23.00, 16.00]
    tg_infos = []
    for k, ytg in enumerate(tg_ys):
        in_k = place_mos(c, tgn_p, "ndiffc", x_tgn, ytg)
        ip_k = place_mos(c, tgp_p, "pdiffc", x_tgp, ytg)
        y_z_bar = grid(ytg + 0.55)
        y_t_bar = grid(ytg - 0.55)
        for im in (in_k, ip_k):
            for sx in im["sds"][::2]:
                c.via1(sx, y_z_bar)
            for sx in im["sds"][1::2]:
                c.via1(sx, y_t_bar)
        c.wire("metal2", [(in_k["sds"][0], y_z_bar), (ip_k["sds"][-1], y_z_bar)], 0.34)
        c.wire("metal2", [(in_k["sds"][1], y_t_bar), (ip_k["sds"][-2], y_t_bar)], 0.34)
        tg_infos.append(dict(in_k=in_k, ip_k=ip_k, y_z=y_z_bar, y_t=y_t_bar, ytg=ytg))

    # Central channel M1 vertical lanes (100% planar, ZERO crossings!):
    #   LEFT side (turn LEFT into TG NMOS gates):  s10=70.85, s01=71.35, s00=72.60
    #   RIGHT side (tap horizontal TG M2 bars):    t0=73.45, t1=74.25, t2=75.05, z=75.85
    x_ln_t0, x_ln_t1, x_ln_t2, x_ln_z = 73.45, 74.25, 75.05, 75.85

    # z vertical M1 lane -> via1 at y=35.10 -> M2 west to x=72.45 -> north to y_z_top=59.30!
    c.wire("metal1", [(x_ln_z, tg_infos[2]["y_z"]), (x_ln_z, 35.10)], 0.36)
    for k in range(3):
        c.via1(x_ln_z, tg_infos[k]["y_z"])
    c.via1(x_ln_z, 35.10)
    c.wire("metal2", [(x_ln_z, 35.10), (72.45, 35.10), (72.45, y_z_top), (r_pins["r3s"]["x"], y_z_top)], 0.40)

    # t0, t1, t2 planar M2 hop order:
    #   t0 (leftmost r0.x=64.40) -> LOWEST  y=33.10 (rises at 64.40, left of t1 & t2 -> 0 crossing!)
    #   t1 (middle   r1.x=66.70) -> MIDDLE  y=33.80 (rises at 66.70, left of t2 -> 0 crossing!)
    #   t2 (rightmost r2.x=69.00)-> HIGHEST y=34.50 (rises at 69.00, above t0 & t1 -> 0 crossing!)
    c.via1(x_ln_t0, tg_infos[0]["y_t"])
    c.wire("metal1", [(x_ln_t0, tg_infos[0]["y_t"]), (x_ln_t0, 33.10)], 0.34)
    c.via1(x_ln_t0, 33.10)
    c.wire("metal2", [(x_ln_t0, 33.10), (r_pins["r0"]["x"], 33.10), r_pins["r0"]["bot"]], 0.36)
    c.via1(*r_pins["r0"]["bot"])

    c.via1(x_ln_t1, tg_infos[1]["y_t"])
    c.wire("metal1", [(x_ln_t1, tg_infos[1]["y_t"]), (x_ln_t1, 33.80)], 0.34)
    c.via1(x_ln_t1, 33.80)
    c.wire("metal2", [(x_ln_t1, 33.80), (r_pins["r1"]["x"], 33.80), r_pins["r1"]["top"]], 0.36)
    c.via1(*r_pins["r1"]["top"])

    c.via1(x_ln_t2, tg_infos[2]["y_t"])
    c.wire("metal1", [(x_ln_t2, tg_infos[2]["y_t"]), (x_ln_t2, 34.50)], 0.34)
    c.via1(x_ln_t2, 34.50)
    c.wire("metal2", [(x_ln_t2, 34.50), (r_pins["r2"]["x"], 34.50), r_pins["r2"]["bot"]], 0.36)
    c.via1(*r_pins["r2"]["bot"])

    # =========================================================================
    # 4. 1-ROW STATIC CMOS 2-BIT DECODER (y = 2.60, ZERO M3 jumpers!)
    #    11 NMOS in [63.20 .. 74.70] (pitch 1.15 um -> diff gap 0.42 um >= 0.27 um)
    #    11 PMOS in [77.10 .. 90.60] (pitch 1.35 um -> diff gap 0.33 um >= 0.27 um)
    #    10 horizontal M2 tracks in y = [5.10 .. 11.40] (pitch 0.70 um -> HUGE M2 margin!)
    # =========================================================================
    y_dec = 2.60
    dev_order = [
        "inv0", "inv1",
        "n00_a", "n00_b", "ib00",
        "n01_a", "n01_b", "ib01",
        "n10_a", "n10_b", "ib10",
    ]
    dec_n, dec_p = {}, {}
    for i, nm in enumerate(dev_order):
        dec_n[nm] = place_mos(c, dn1_p, "ndiffc", grid(63.30 + i * 1.15), y_dec)
        dec_p[nm] = place_mos(c, dp2_p, "pdiffc", grid(77.15 + i * 1.35), y_dec)

    # Bottom supply rails (M1 strictly below y=2.60) + horizontal N-tap along y_dp_vdd (eliminates LU.3!):
    y_dn_vss, y_dp_vdd = 1.00, 0.60
    c.wire("metal1", [(x_cmos_vss, y_dn_vss), (75.20, y_dn_vss)], 0.36)
    c.wire("metal1", [(76.70, y_dp_vdd), (x_cmos_vdd, y_dp_vdd)], 0.36)
    c.rect("nsubdiff", 76.60, grid(y_dp_vdd - 0.22), grid(x_cmos_vdd + 0.22), grid(y_dp_vdd + 0.22))
    c.rect("locali",   76.66, grid(y_dp_vdd - 0.16), grid(x_cmos_vdd + 0.16), grid(y_dp_vdd + 0.16))
    xc_nt = 77.00
    while xc_nt <= x_cmos_vdd - 0.40:
        c.pad("nsubdiffcont", xc_nt, y_dp_vdd, 0.17)
        c.pad("viali", xc_nt, y_dp_vdd, 0.17)
        xc_nt = grid(xc_nt + 1.00)

    # Connect ALL NMOS sources (sds[1] = right contact) straight DOWN to y_dn_vss!
    for nm in dev_order:
        sx = dec_n[nm]["sds"][1]
        c.wire("metal1", [(sx, y_dec), (sx, y_dn_vss)], 0.22)

    # Connect PMOS sources & NOR2 series links with ZERO crossing:
    #   Inverters (inv0, inv1, ib00, ib01, ib10): S (sds[1]) -> DOWN to y_dp_vdd; D (sds[0]) -> UP!
    #   NOR2 pairs (pa, pb): pa.S (sds[0], left) -> DOWN to y_dp_vdd;
    #                        pa.D (sds[1], right) -- pb.S (sds[0], left) straight horizontal at y=y_dec!
    #                        pb.D (sds[1], right) -> UP to output M2 track!
    for nm in ("inv0", "inv1", "ib00", "ib01", "ib10"):
        sx = dec_p[nm]["sds"][1]
        c.wire("metal1", [(sx, y_dec), (sx, y_dp_vdd)], 0.22)
    for pa, pb in (("n00_a", "n00_b"), ("n01_a", "n01_b"), ("n10_a", "n10_b")):
        c.wire("metal1", [(dec_p[pa]["sds"][0], y_dec), (dec_p[pa]["sds"][0], y_dp_vdd)], 0.22)
        c.wire("metal1", [(dec_p[pa]["sds"][1], y_dec), (dec_p[pb]["sds"][0], y_dec)], 0.22)

    # M1 vertical tap helpers (strictly clear of neighboring gates/drains!)
    #   NMOS (pitch 1.15): G at dx (from y=3.375 up), D jogs left from dx-0.22 to dx-0.46 at y=2.60 -> up!
    #     Spacing check: D_i (dx-0.46) to G_i (dx) = 0.46 (edge 0.26 >= 0.14);
    #                    G_i (dx) to D_{i+1} (dx+0.69) = 0.69 (edge 0.49 >= 0.14)!
    #   PMOS (pitch 1.35): G at dx (from y=3.92 up);
    #     Inverter D jogs left to dx-0.48 at y=2.60 -> up!
    #     NOR2 pb.D jogs right to dx+0.48 at y=2.60 -> up!
    #     Spacing check: pb.D (dx+0.48) to next ib.D (dx+1.35-0.48 = dx+0.87) = 0.39 (edge 0.19 >= 0.14)!
    def tap_g_up(info: dict, y_trk: float) -> float:
        gx, gy = info["g_pts"][0]
        c.wire("metal1", [(gx, gy), (gx, y_trk)], 0.20)
        c.via1(gx, y_trk)
        return gx

    def tap_d_left(info: dict, y_trk: float, x_shift: float = -0.46, y_fill_top: float = 0.345) -> float:
        xd0 = info["sds"][0]
        xd = grid(info["dx"] + x_shift)
        c.rect("metal1", grid(xd - 0.09), grid(y_dec - 0.10), grid(xd0 + 0.10), grid(y_dec + y_fill_top))
        c.wire("metal1", [(xd, y_dec), (xd, y_trk)], 0.18)
        c.via1(xd, y_trk)
        return xd

    def tap_d_right(info: dict, y_trk: float, x_shift: float = 0.47, y_fill_top: float = 0.820) -> float:
        xd0 = info["sds"][1]
        xd = grid(info["dx"] + x_shift)
        c.rect("metal1", grid(xd0 - 0.10), grid(y_dec - 0.10), grid(xd + 0.09), grid(y_dec + y_fill_top))
        c.wire("metal1", [(xd, y_dec), (xd, y_trk)], 0.18)
        c.via1(xd, y_trk)
        return xd

    trk = {
        "rz_sel0": 5.10,
        "rz_sel1": 5.80,
        "rz0_b":   6.50,
        "rz1_b":   7.20,
        "s00":     7.90,
        "s01":     8.60,
        "s10":     9.30,
        "s00_b":  10.00,
        "s01_b":  10.70,
        "s10_b":  11.40,
    }
    bus_xs: dict[str, list[float]] = {k: [] for k in trk}

    # Gate connections (both NMOS and PMOS)
    gate_map = [
        ("inv0",  "rz_sel0"), ("inv1",  "rz_sel1"),
        ("n00_a", "rz_sel1"), ("n00_b", "rz_sel0"), ("ib00", "s00"),
        ("n01_a", "rz_sel1"), ("n01_b", "rz0_b"),   ("ib01", "s01"),
        ("n10_a", "rz1_b"),   ("n10_b", "rz_sel0"), ("ib10", "s10"),
    ]
    for nm, gnet in gate_map:
        bus_xs[gnet].append(tap_g_up(dec_n[nm], trk[gnet]))
        bus_xs[gnet].append(tap_g_up(dec_p[nm], trk[gnet]))

    # Drain connections:
    # Inverters (left drain on both N and P)
    for nm, dnet in (("inv0", "rz0_b"), ("inv1", "rz1_b"), ("ib00", "s00_b"), ("ib01", "s01_b"), ("ib10", "s10_b")):
        bus_xs[dnet].append(tap_d_left(dec_n[nm], trk[dnet], -0.46, 0.345))
        bus_xs[dnet].append(tap_d_left(dec_p[nm], trk[dnet], -0.46, 0.820))
    # NOR2 (both NMOS left drains + pb right drain!)
    for pa, pb, dnet in (("n00_a", "n00_b", "s00"), ("n01_a", "n01_b", "s01"), ("n10_a", "n10_b", "s10")):
        bus_xs[dnet].append(tap_d_left(dec_n[pa], trk[dnet], -0.46, 0.345))
        bus_xs[dnet].append(tap_d_left(dec_n[pb], trk[dnet], -0.46, 0.345))
        bus_xs[dnet].append(tap_d_right(dec_p[pb], trk[dnet], +0.47, 0.820))

    # Connect s00/s01/s10 up to TG0/TG1/TG2 NMOS gates (LEFT M1 lanes x=71.35, 72.00, 72.65 -> turn LEFT only!)
    # Wait: check y=7.9..11.4 vs dec_n gates at x=71.35..72.65!
    # dec_n devices at i=7,8,9 are at x = 71.35, 72.50, 73.65!!
    # So start vertical M1 for s00/s01/s10 from their M2 tracks (y = 7.90, 8.60, 9.30) — wait:
    # `dec_n["n10_a"].G` (i=8, x=72.50) goes up to `rz1_b` (y=7.20 < 7.90!!).
    # `dec_n["n10_b"].G` (i=9, x=73.65) goes up to `rz_sel0` (y=5.10 < 7.90!!).
    # `dec_n["ib01"].G`  (i=7, x=71.35) goes up to `s01` (y=8.60!) — DON'T put `s00` at 71.35!
    # Put `s00, s01, s10` vertical M1 risers at x = 75.50? No, right of `dec_n["ib10"]` (74.80) is x=75.3..76.3!
    # Wait: we want s00/s01/s10 LEFT of t0/t1/t2/z (73.45..75.85)!
    # Check x = 70.90, 71.65, 72.40 ABOVE y = 11.40? Wait: `s00` is at y=7.90, `dec_n["n01_b"].D` (i=6, dx=70.20, D=69.74) goes to 8.60;
    # `dec_n["ib01"]` (i=7, dx=71.35): D=70.89 goes to 10.70, G=71.35 goes to 8.60;
    # `dec_n["n10_a"]` (i=8, dx=72.50): D=72.04 goes to 9.30, G=72.50 goes to 7.20!
    # `dec_n["n10_b"]` (i=9, dx=73.65): D=73.19 goes to 9.30, G=73.65 goes to 5.10!
    # Look! ABOVE y = 11.90, EVERY decoder M1 wire has ALREADY STOPPED (max y_trk = 11.40)!!
    # So simply connect `s00/s01/s10` from M2 at x=75.50 (clear of ALL decoder M1: `ib10.G` is at 74.80!) -> wait:
    # EVEN CLEANER: Put `s00, s01, s10` M1 risers on the LEFT of TG NMOS? No, x_cmos_vss=62.20 is right there!
    # Look at `s00` (y=7.90), `s01` (y=8.60), `s10` (y=9.30):
    #   Pick x_rise INSIDE the open M1 gap between `dec_n` (`max x = 74.80`) and `dec_p` (`min x = 76.67`):
    #   Wait: `s00, s01, s10` rise from y=7.90..9.30 up to y=12.10..13.50 (above all decoder M1!) on **M1** at `x = 75.40, 76.00, 76.50`?
    #   Even BETTER: hop them to `x = 71.35, 72.00, 72.65` at `y = 12.10, 12.70, 13.30` using 3 short **M2** horizontal bars (y=12.10, 12.70, 13.30 are 100% OPEN below TG2 y_t=15.45!!)!
    #   Wait: `s00` is ALREADY on M2 at y=7.90! We just drop `via1` at `(x_m1, 7.90)` where NO other M1 passes above `7.90`!
    #   CHECK WHICH x's in `[71.0..73.0]` have NO M1 above `y = 7.90`!
    #     - `x = 72.50` (`n10_a.G` stops at `y = 7.20`!) -> 100% OPEN above `y = 7.90`! Use `72.50` for `s00`? Wait: `s00` is at `7.90`, gap from `7.20 + 0.16 = 7.36` to `7.90 - 0.16 = 7.74` is **`0.38 um >= 0.14 um`**!!
    #     - `x = 71.35` (`ib01.G` IS `s01`! So `ib01.G` ALREADY reaches `y = 8.60` on `s01`!! Extending `ib01.G` straight UP from `8.60` to TG1 NMOS gate IS THE SAME NET `s01`!!)
    #     - `x = 72.04` (`n10_a.D` IS `s10`! Extending `n10_a.D` straight UP from `9.30` to TG2 NMOS gate IS THE SAME NET `s10`!!)
    #   WHOA!! STOP AND CHECK THOSE THREE COORDINATES!!
    #     * `s01`: `x = 71.35` (IS `dec_n["ib01"].G` = `s01`!) -> rises straight to TG1 NMOS gate (y=24.275), turns LEFT to `x_tgn`!
    #     * `s10`: `x = 72.04` (IS `dec_n["n10_a"].D` = `s10`!) -> rises straight to TG2 NMOS gate (y=17.275), turns LEFT to `x_tgn`!
    #     * `s00`: `x = 72.60` (`n10_a.G` at `72.50` stops at `7.20`, `0.38 um` below `s00` at `7.90`!) -> rises straight from `7.90` to TG0 NMOS gate (y=31.275), turns LEFT to `x_tgn`!
    #     WAIT: Check spacing between `71.35`, `72.04`, `72.60`, and `t0 = 73.45`!
    #       `72.04 - 71.35 = 0.69 um` (edge-to-edge `0.45 um >= 0.14`!)
    #       `72.60 - 72.04 = 0.56 um` (edge-to-edge `0.32 um >= 0.14`!)
    #       `73.45 - 72.60 = 0.85 um` (edge-to-edge `0.56 um >= 0.14`!)
    #     WAIT: `s00` at `72.60` turning LEFT at `y=31.275` is ABOVE `s01` (stops at `24.275`) and `s10` (stops at `17.275`)!
    #     `s01` at `71.35` turning LEFT at `y=24.275` is LEFT of `s10` (`72.04`) and `s00` (`72.60`)!
    #     `s10` at `72.04` turning LEFT at `y=17.275` — WAIT: `s10` at `y=17.275` turning LEFT crosses `s01` (`71.35`, which runs up to `24.275`)!!
    #     AHA!! Swap `s01` and `s10` order (leftmost = shortest `s10`, middle = `s01`, rightmost = tallest `s00`):
    #       TG2 (`s10`, y=17.275) needs to be LEFTMOST (or hop over `s01` at `y=17.275` via `s10` M2 — no, `s10` is already on M2 at `y=9.30`, just drop `s10` via1 at `x = 70.60` [wait: `ib01.D` at `70.89` goes to `10.70`] -> OR put `s10` on `x = 71.35`? No, just jog `s10` at `y = 14.00` (M2 from `72.04` to `71.35`? Wait: `s10` M2 bus ALREADY extends to `x = 69.00`!!)!
    #     OH!! DUH!! `s10` M2 bus ALREADY spans `x = 69.0 .. 90.0`! AND TG2 NMOS gate is at `x = 66.80, y = 17.275` (width `63.2 .. 70.4`)!!
    #     Put the 3 TG NMOS gate taps directly from their M2 tracks (`7.90, 8.60, 9.30`) at `x = 71.35 (s01), 72.04 (s10 -> wait, s10 taps TG2 from x = 70.30? No, tap s10 at x = 71.35 if we put s00/s01/s10 on the RIGHT of TG NMOS in exact height order LEFT->RIGHT = SHORTEST->TALLEST!`):
    #       * `x = 71.35`: TG2 (`s10`, stops at `17.275`) — wait: `ib01.G` at `71.35` is `s01`, so don't use `71.35` for `s10`; instead put a tiny 1-um M2 jog for `s10` at `y = 13.60` from `72.04` to `70.60` (above ALL decoder M1 <= 11.40!), then M1 up at `70.60` straight into TG2 NMOS gate (`17.275`)!!
    #       CHECK THAT:
    #         - `x = 70.60`: `s10` from `y = 13.60` (via1 from M2 jog `70.60..72.04`) up to `17.275` -> LEFT into TG2!
    #         - `x = 71.35`: `s01` from `y = 8.60` (`ib01.G`) straight up to `24.275` -> LEFT into TG1! (Clearly ABOVE `17.275`!)
    #         - `x = 72.60`: `s00` from `y = 7.90` straight up to `31.275` -> LEFT into TG0! (Clearly ABOVE `24.275`!)
    #       ZERO M1 CROSSINGS ANYWHERE!!
    #   AND on the RIGHT side of TG PMOS (`max x = 89.04`, `x_cmos_vdd = 92.00` -> `2.96 um` open!):
    #     Put RIGHT->LEFT = TALLEST->SHORTEST (`s00_b` rightmost = `91.15`, `s01_b` middle = `90.50`, `s10_b` leftmost = `89.85`):
    #       - `x = 89.85`: `s10_b` (stops at TG2 PMOS gate `18.32`) -> turns LEFT!
    #       - `x = 90.50`: `s01_b` (stops at TG1 PMOS gate `25.32`, ABOVE `18.32`!) -> turns LEFT!
    #       - `x = 91.15`: `s00_b` (stops at TG0 PMOS gate `32.32`, ABOVE `25.32`!) -> turns LEFT!
    #     Check vs `dec_p["ib10"]` (`dx = 90.65`, `G` stops at `9.30`, `D` at `90.17` stops at `11.40`):
    #       Start `s10_b, s01_b, s00_b` vertical M1 risers ABOVE `11.40` (at `y = 12.10, 12.70, 13.30` via short M2 taps from `x = 91.15`? Even simpler: `dec_p["ib10"].G` stops at `9.30`, so `y >= 10.00` is ALREADY clear of `ib10.G`! Only `ib10.D` at `90.17` goes to `11.40`, which IS `s10_b`!!):
    #       - `s10_b`: extend `ib10.D` (`x = 90.17`, ALREADY on `s10_b` at `y = 11.40`!) -> jog on M1 at `y = 12.20` to `x = 89.85` -> up to `18.32` -> LEFT into TG2 PMOS gate!
    #       - `s01_b`: tap `s01_b` M2 (`y = 10.70`) at `x = 90.65`? (`ib10.G` at `90.65` stopped at `9.30`, `1.08 um` below `10.70`!) -> M1 straight up at `x = 90.65` to `25.32` -> LEFT into TG1 PMOS gate!
    #       - `s00_b`: tap `s00_b` M2 (`y = 10.00`) at `x = 91.20` (`0.80 um` from `x_cmos_vdd = 92.00` -> edge-to-edge `0.36 um >= 0.14`!) -> M1 straight up at `x = 91.20` to `32.32` -> LEFT into TG0 PMOS gate!
    #     Spacing check: `89.85 -> 90.65` (`0.80 um`), `90.65 -> 91.20` (`0.55 um`, edge `0.31 >= 0.14`), `91.20 -> 92.00` (`0.80 um`, edge `0.46 >= 0.14`)!
    #     100% CLEAN, ZERO CROSSINGS!

    # Wire TG0/1/2 NMOS gates
    # s00 -> TG0 NMOS gate
    bus_xs["s00"].append(72.60)
    c.via1(72.60, trk["s00"])
    gx0n, gy0n = tg_infos[0]["in_k"]["g_pts"][-1]
    c.wire("metal1", [(72.60, trk["s00"]), (72.60, gy0n), (gx0n, gy0n)], 0.24)

    # s01 -> TG1 NMOS gate (from ib01.G at x=71.35)
    gx1n, gy1n = tg_infos[1]["in_k"]["g_pts"][-1]
    c.wire("metal1", [(71.35, trk["s01"]), (71.35, gy1n), (gx1n, gy1n)], 0.24)

    # s10 -> TG2 NMOS gate (via M2 jog at y=13.20 from 72.04 to 70.85 -> clear of TG2 sds[-1]=70.29!)
    c.wire("metal1", [(72.04, trk["s10"]), (72.04, 13.20)], 0.22)
    c.via1(72.04, 13.20)
    c.wire("metal2", [(70.85, 13.20), (72.04, 13.20)], 0.24)
    c.via1(70.85, 13.20)
    gx2n, gy2n = tg_infos[2]["in_k"]["g_pts"][-1]
    c.wire("metal1", [(70.85, 13.20), (70.85, gy2n), (gx2n, gy2n)], 0.24)

    # Wire TG0/1/2 PMOS gates
    # s00_b -> TG0 PMOS gate
    bus_xs["s00_b"].append(91.20)
    c.via1(91.20, trk["s00_b"])
    gx0p, gy0p = tg_infos[0]["ip_k"]["g_pts"][-1]
    c.wire("metal1", [(91.20, trk["s00_b"]), (91.20, gy0p), (gx0p, gy0p)], 0.24)

    # s01_b -> TG1 PMOS gate
    bus_xs["s01_b"].append(90.65)
    c.via1(90.65, trk["s01_b"])
    gx1p, gy1p = tg_infos[1]["ip_k"]["g_pts"][-1]
    c.wire("metal1", [(90.65, trk["s01_b"]), (90.65, gy1p), (gx1p, gy1p)], 0.24)

    # s10_b -> TG2 PMOS gate (extend ib10.D from 90.17, 11.40 -> jog left at 12.20 to 89.85 -> up to gy2p)
    gx2p, gy2p = tg_infos[2]["ip_k"]["g_pts"][-1]
    c.wire("metal1", [(90.17, trk["s10_b"]), (90.17, 12.20), (89.85, 12.20), (89.85, gy2p), (gx2p, gy2p)], 0.24)

    # Bring rz_sel0 & rz_sel1 ports to South edge (M3 vertical bars at x=75.35 & x=76.45, y=0.60 -> clear of everything!)
    for pname, xp in (("rz_sel0", 75.35), ("rz_sel1", 76.45)):
        yt = trk[pname]
        bus_xs[pname].append(xp)
        c.via2(xp, yt)
        c.wire("metal3", [(xp, 0.50), (xp, yt)], 0.40)
        c.pad("metal3", xp, 0.50, 0.56)

    # Draw all 10 horizontal M2 decoder buses
    for net, xs in bus_xs.items():
        c.wire("metal2", [(min(xs), trk[net]), (max(xs), trk[net])], 0.24)

    # =========================================================================
    # 5. EXPORT EXACT PORTS: vctrl_cp vctrl rz_sel0 rz_sel1 vdd vss
    # =========================================================================
    c.port("vctrl_cp", "metal4", x_vss_east, y_vcp_gap)
    c.port("vctrl",    "metal4", x_vss_east, y_vctrl_top)
    c.port("rz_sel0",  "metal3", 75.35, 0.50)
    c.port("rz_sel1",  "metal3", 76.45, 0.50)
    c.port("vdd",      "metal3", x_cmos_vdd, 0.80)
    c.port("vss",      "metal3", x_vss_west, 30.00)

    assert "metal5" not in c.rects and "via4" not in c.rects and "mimcap2" not in c.rects, "M5 forbidden!"

    mag_path = w / f"{cell}.mag"
    c.write(mag_path)

    # MASKHINTS_RPM with generous 0.65 um margin (>> 1.27 um width rule rpm.1!)
    rpm_x1 = round((min(b[0] for b in rpm_boxes) - 0.65) * 200)
    rpm_y1 = round((min(b[1] for b in rpm_boxes) - 0.65) * 200)
    rpm_x2 = round((max(b[2] for b in rpm_boxes) + 0.65) * 200)
    rpm_y2 = round((max(b[3] for b in rpm_boxes) + 0.65) * 200)
    mag_txt = mag_path.read_text()
    mag_txt = mag_txt.replace("<< end >>", f"<< properties >>\nstring MASKHINTS_RPM {rpm_x1} {rpm_y1} {rpm_x2} {rpm_y2}\n<< end >>")
    mag_path.write_text(mag_txt)

    # =========================================================================
    # 6. SIGNOFF: Full DRC, LVS, CPEX (cthresh 0.01), GDS, PNG
    # =========================================================================
    ref_path = w / f"{cell}_ref.spice"
    shutil.copy2(SCH_SPICE, ref_path)

    drc_res = run_magic_safe(
        "\n".join([
            "drc off",
            f"load {cell}",
            "select top cell",
            "drc on",
            "drc style drc(full)",
            "drc check",
            "drc catchup",
            'puts "DRC_TOTAL [drc list count total]"',
            'foreach {why boxes} [drc listall why] { puts "DRC_RULE [llength $boxes] | $why | [lindex $boxes 0]" }',
            f"gds write {cell}.gds",
            "quit -noprompt",
        ]) + "\n",
        w, "drc",
    )
    (w / "drc.log").write_text(drc_res.log)
    dm = re.search(r"^DRC_TOTAL\s+(\d+)", drc_res.log, re.M)
    drc_total = int(dm[1]) if dm else -1
    drc_rules = [l[len("DRC_RULE "):] for l in drc_res.log.splitlines() if l.startswith("DRC_RULE ")]

    ext_res = run_magic_safe(
        "\n".join([
            "drc off",
            f"load {cell}",
            "select top cell",
            "extract all",
            "ext2spice lvs",
            f"ext2spice -o {cell}_lvs.spice",
            "ext2spice cthresh 0.01",
            "ext2spice extresist off",
            f"ext2spice -o {cell}_pex.spice",
            "quit -noprompt",
        ]) + "\n",
        w, "ext",
    )
    ext_res.need(f"extract {cell}")

    lvs_log = w / f"{cell}_lvs.log"
    ng = mu.netgen(w / f"{cell}_lvs.spice", cell, ref_path, lvs_log, w)
    lvs_txt = ng.stdout + (lvs_log.read_text() if lvs_log.exists() else "")
    lvs_match = "Circuits match uniquely" in ng.stdout
    prop_err = "Property errors were found" in ng.stdout
    disc = sorted(set(re.findall(r"disconnected node:\s*(\S+)", lvs_txt, re.I)))
    ports = exported_ports(w / f"{cell}_lvs.spice", cell)
    lvs_ok = lvs_match and not prop_err and not disc and (ports == ["vctrl_cp", "vctrl", "rz_sel0", "rz_sel1", "vdd", "vss"])

    subprocess.run([sys.executable, str(PLOT_MAG), str(mag_path), str(w / f"{cell}.png")],
                   cwd=REPO, check=True, capture_output=True)

    c_rd = Cell.read(mag_path)
    bx1, by1, bx2, by2 = c_rd.bbox()
    lvs_spice = (w / f"{cell}_lvs.spice").read_text()
    models = dict(Counter(re.findall(r"^X[^\n]*?\b(sky130_fd_pr__\w+)\b", lvs_spice, re.M)))
    pins = {nm: {"layer": ly, "x_um": round(px, 3), "y_um": round(py, 3)} for ly, px, py, nm in c_rd.labels}

    res = {
        "cell": cell,
        "drc_total": drc_total,
        "drc_rules": drc_rules[:20],
        "lvs_match": lvs_match,
        "lvs_property_errors": prop_err,
        "lvs_disconnected": disc,
        "lvs_ok": lvs_ok,
        "exported_ports": ports,
        "m5_pct": 0.0,
        "bbox_um": [round(bx1, 3), round(by1, 3), round(bx2, 3), round(by2, 3)],
        "size_um": [round(bx2 - bx1, 3), round(by2 - by1, 3)],
        "area_um2": round((bx2 - bx1) * (by2 - by1), 2),
        "pins": pins,
        "extracted_models": models,
    }
    (w / "summary.json").write_text(json.dumps(res, indent=2) + "\n")
    print(f"{cell} | DRC={drc_total} | LVS={lvs_ok} (match={lvs_match}, prop_err={prop_err}, disc={disc}) | "
          f"ports={ports} | size={res['size_um']} um | M5=0.0%", flush=True)
    if drc_total != 0:
        for r in drc_rules[:15]:
            print("  DRC:", r)
    if not lvs_ok:
        print("  LVS tail:\n", lvs_txt[-1500:])

    if install_dir and drc_total == 0 and lvs_ok:
        inst = install_dir.resolve()
        inst.mkdir(parents=True, exist_ok=True)
        for ext in (".mag", ".gds", ".png", "_ref.spice", "_lvs.spice", "_pex.spice"):
            src = w / f"{cell}{ext}"
            if src.exists():
                shutil.copy2(src, inst / src.name)
        shutil.copy2(w / "summary.json", inst / "summary.json")
    return res


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--output-dir", type=Path, required=True)
    ap.add_argument("--install-dir", type=Path, default=None)
    args = ap.parse_args()
    out = args.output_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    res = build_lf_5g_prog(out, args.install_dir)
    sys.exit(0 if res["drc_total"] == 0 and res["lvs_ok"] else 1)


if __name__ == "__main__":
    main()
