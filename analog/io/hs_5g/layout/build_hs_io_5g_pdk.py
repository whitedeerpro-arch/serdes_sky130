#!/usr/bin/env python3
"""SKY130A 5.0 Gb/s HS I/O, Low-C Dual-Diode ESD, Stacked M5/M4 T-Coil & 1.8 V Rail Clamp
Parameterized Physical PDK Layout Generator & Signoff Suite.

Follows the 5-stage senior analog layout flow (`sky130-analog-layout` skill):
  Stage 1: Design Intent & Constraint Contract (EM/HBM widths, matching, M5=0% on clamp)
  Stage 2: Perimeter Port Plan & Flyline Pre-Check (100% perimeter pins, 0 crossings, GSSG pitch)
  Stage 3: Multi-Budget Pareto Floorplan (horizontal GSSG strip vs tall stack)
  Stage 4: Topology-Aware Placement (native `sky130::*_draw` primitives, shared wells, <=10 um taps)
  Stage 5: Routing Last & Quantitative Quality Gates (Magic `drc(full)`=0, Netgen LVS=MATCH,
           CPEX extraction, crisp white-background PNG rendering for visual audit).

Generates 3 modular PDK cells + 1 assembled GSSG-ready HS I/O cell under
`analog/io/hs_5g/layout/variants/hs_io_5g_pdk/`:
  1. `serdes_5g_hs_pad_esd_pdk`   : 60x60 um oct M5+glass bondpad + 4x(1x50 um) 11v0 dual-diode ESD
  2. `serdes_5g_tcoil_m5m4_pdk`   : openEMS-matched stacked M5/M4 bridged T-coil + MIM Cb bridge cap
  3. `serdes_5g_esd_clamp_1v8_pdk`: 1.8 V local RC-triggered 1800 um L=0.20 um BigFET clamp (M5 = 0%!)
  4. `serdes_5g_hs_io_cell_pdk`   : assembled single-pin 5G HS I/O cell (Pad + T-Coil + Cb + 2 kV ESD)

Strictly isolated: writes ONLY under `analog/io/hs_5g/layout/`, `results/analog/io/hs_io_5g_20261129/`,
and `results/preview_20261127/images/hs_io_5g_*.png`. Never modifies any existing repo files.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Polygon as MplPolygon, Rectangle

REPO = Path(__file__).resolve().parents[4]
LAYOUT_VERIF = REPO / "verification/layout"
EM_SCRIPT_DIR = REPO / "verification/em"
for p in (LAYOUT_VERIF, EM_SCRIPT_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from check import exported_ports  # noqa: E402
from geometry import Cell  # noqa: E402
import magicutil as mu  # noqa: E402
import run_hs_io_tcoil_openems as em_tcoil  # noqa: E402

VARIANT_DIR = Path(__file__).resolve().parent / "variants" / "hs_io_5g_pdk"
SPICE_DIR = Path(__file__).resolve().parents[1] / "spice"
RESULTS_DIR = REPO / "results" / "analog" / "io" / "hs_io_5g_20261129" / "layout_signoff"
EM_SUMMARY = REPO / "results" / "em" / "hs_io_tcoil_20261129" / "summary.json"
PREVIEW_DIR = REPO / "results" / "preview_20261127" / "images"

N_STD = "sky130_fd_pr__nfet_01v8"
P_STD = "sky130_fd_pr__pfet_01v8"
R_0P35 = "sky130_fd_pr__res_high_po_0p35"
R_0P69 = "sky130_fd_pr__res_high_po_0p69"
MIM1 = "sky130_fd_pr__cap_mim_m3_1"
DN_11V = "sky130_fd_pr__diode_pw2nd_11v0"
DP_11V = "sky130_fd_pr__diode_pd2nw_11v0"


def grid(x: float) -> float:
    return round(round(x / 0.005) * 0.005, 3)


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def oct_pts(d_um: float, cx: float = 0.0, cy: float = 0.0) -> list[tuple[float, float]]:
    r = d_um / 2.0
    a = grid(r * (math.sqrt(2.0) - 1.0))
    return [
        (grid(cx + r), grid(cy + a)), (grid(cx + a), grid(cy + r)),
        (grid(cx - a), grid(cy + r)), (grid(cx - r), grid(cy + a)),
        (grid(cx - r), grid(cy - a)), (grid(cx - a), grid(cy - r)),
        (grid(cx + a), grid(cy - r)), (grid(cx + r), grid(cy - a)),
    ]


class PdkCache:
    """Cached native `sky130::*_draw` primitive builder under RESULTS_DIR/_pdk_cache."""

    def __init__(self, cache_dir: Path) -> None:
        self.cache_dir = cache_dir.resolve()
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._mem: dict[str, Cell] = {}

    def _key(self, model: str, params: dict[str, Any]) -> str:
        items = "_".join(f"{k}{str(v).replace('.', 'p').replace('-', 'm')}" for k, v in sorted(params.items()))
        return f"{model.replace('sky130_fd_pr__', '')}__{items}"

    def device(self, model: str, params: dict[str, Any]) -> Cell:
        key = self._key(model, params)
        if key not in self._mem:
            mag = self.cache_dir / f"{key}.mag"
            if not mag.exists():
                mu.new_cell(mag)
                pstr = " ".join(f"{k} {v}" for k, v in params.items())
                tcl = self.cache_dir / f"{key}.tcl"
                tcl.write_text(
                    f"drc off\nload {key}\nbox values 0 0 0 0\n"
                    f"set p [dict merge [sky130::{model}_defaults] [dict create {pstr}]]\n"
                    f"sky130::{model}_draw $p\nsave {key}\nquit -noprompt\n"
                )
                res = mu.run_magic(tcl, self.cache_dir, timeout=120)
                (self.cache_dir / f"{key}.log").write_text(res.log)
                res.need(key)
            c = Cell.read(mag)
            c.rects.pop("checkpaint", None)
            self._mem[key] = c
        src = self._mem[key]
        out = Cell()
        out.rects = {k: list(v) for k, v in src.rects.items()}
        out.labels = list(src.labels)
        return out

    def build_mos(self, model: str, w_f: float, l_f: float, nf: int, is_pmos: bool) -> tuple[Cell, dict]:
        """Draw a compact guard=0 MOS centered at (0, 0) with clipped poly and extracted pin coords."""
        w_f, l_f = grid(w_f), grid(l_f)
        p = self.device(model, dict(w=w_f, l=l_f, nf=nf, conn_gates=0, topc=0, botc=0, guard=0))
        out = Cell()
        cut_layer = "pdiffc" if is_pmos else "ndiffc"
        diff_layer = "pdiff" if is_pmos else "ndiff"
        h_clip = grid(w_f / 2.0 + 0.140)
        skip = ("viali", "metal1", "pwell", "nwell", "checkpaint")
        for layer, rects in p.rects.items():
            if layer in skip:
                continue
            for x1, y1, x2, y2 in rects:
                if layer == "poly":
                    y1 = max(y1, -h_clip)
                    y2 = min(y2, h_clip)
                    if y2 <= y1:
                        continue
                out.rect(layer, grid(x1), grid(y1), grid(x2), grid(y2))
        sds = sorted({grid((r[0] + r[2]) / 2.0) for r in p.rects[cut_layer]})
        gxs = sorted({grid((r[0] + r[2]) / 2.0) for r in p.rects["poly"]})
        diffs = out.rects[diff_layer]
        info = {
            "diff_x1": grid(min(r[0] for r in diffs)),
            "diff_x2": grid(max(r[2] for r in diffs)),
            "diff_y1": grid(-w_f / 2.0),
            "diff_y2": grid(+w_f / 2.0),
            "c_y1": grid(min(r[1] for r in p.rects[cut_layer])),
            "c_y2": grid(max(r[3] for r in p.rects[cut_layer])),
            "poly_y1": grid(-h_clip),
            "poly_y2": grid(+h_clip),
            "s_xs": sds[::2],
            "d_xs": sds[1::2],
            "all_sd_xs": sds,
            "g_xs": gxs,
            "w_f": w_f,
            "l_f": l_f,
            "nf": nf,
        }
        return out, info


# ---------------------------------------------------------------------------
# Low-level DRC-clean drawing helpers
# ---------------------------------------------------------------------------
def poly_cont_pad(c: Cell, x: float, y: float) -> None:
    x, y = grid(x), grid(y)
    c.pad("poly", x, y, 0.27, 0.34)
    c.pad("polycont", x, y, 0.17, 0.17)
    c.pad("locali", x, y, 0.18, 0.34)


def viali_pad(c: Cell, x: float, y: float) -> None:
    x, y = grid(x), grid(y)
    c.pad("viali", x, y, 0.17)
    c.pad("metal1", x, y, 0.29, 0.29)


def via1_pad(c: Cell, x: float, y: float) -> None:
    x, y = grid(x), grid(y)
    c.pad("metal1", x, y, 0.34)
    c.pad("via1", x, y, 0.26)
    c.pad("metal2", x, y, 0.34)


def via2_pad(c: Cell, x: float, y: float) -> None:
    x, y = grid(x), grid(y)
    c.pad("metal2", x, y, 0.44)
    c.pad("via2", x, y, 0.28)
    c.pad("metal3", x, y, 0.52)


def via3_pad(c: Cell, x: float, y: float) -> None:
    x, y = grid(x), grid(y)
    c.pad("metal3", x, y, 0.52)
    c.pad("via3", x, y, 0.32)
    c.pad("metal4", x, y, 0.52)


def via4_pad(c: Cell, x: float, y: float) -> None:
    x, y = grid(x), grid(y)
    c.pad("metal4", x, y, 1.56)
    c.pad("via4", x, y, 1.18)
    c.pad("metal5", x, y, 1.80)


def via_array(c: Cell, vlyr: str, x1: float, y1: float, x2: float, y2: float) -> int:
    """Fill [x1, x2] x [y1, y2] with a centered DRC-clean via array."""
    spec = {
        "viali": (0.17, 0.42, 0.18),
        "via1":  (0.26, 0.56, 0.22),
        "via2":  (0.28, 0.64, 0.26),
        "via3":  (0.32, 0.72, 0.28),
        "via4":  (1.18, 1.90, 0.85),
    }
    sz, pitch, margin = spec[vlyr]
    x1, x2 = sorted((grid(x1), grid(x2)))
    y1, y2 = sorted((grid(y1), grid(y2)))
    xs, ys = [], []
    x = grid(x1 + margin)
    while x <= x2 - margin + 1e-6:
        xs.append(x)
        x = grid(x + pitch)
    y = grid(y1 + margin)
    while y <= y2 - margin + 1e-6:
        ys.append(y)
        y = grid(y + pitch)
    if not xs and (x2 - x1) >= sz + 0.16:
        xs = [grid(0.5 * (x1 + x2))]
    if not ys and (y2 - y1) >= sz + 0.16:
        ys = [grid(0.5 * (y1 + y2))]
    if len(xs) > 1:
        ox = grid(0.5 * ((x1 + x2) - (xs[0] + xs[-1])))
        xs = [grid(v + ox) for v in xs]
    if len(ys) > 1:
        oy = grid(0.5 * ((y1 + y2) - (ys[0] + ys[-1])))
        ys = [grid(v + oy) for v in ys]
    cnt = 0
    for xv in xs:
        for yv in ys:
            c.pad(vlyr, xv, yv, sz)
            cnt += 1
    return cnt


def draw_tap_h(c: Cell, diff_lyr: str, x1: float, x2: float, y: float, half_w: float = 0.20, m1_w: float = 0.44) -> None:
    x1, x2, y = grid(x1), grid(x2), grid(y)
    c.rect(diff_lyr, x1, grid(y - half_w), x2, grid(y + half_w))
    c.rect("locali", x1, grid(y - 0.12), x2, grid(y + 0.12))
    if (x2 - x1) >= 0.48:
        c.rect(diff_lyr + "cont", grid(x1 + 0.14), grid(y - 0.085), grid(x2 - 0.14), grid(y + 0.085))
    c.rect("metal1", x1, grid(y - m1_w / 2.0), x2, grid(y + m1_w / 2.0))
    xv = grid(x1 + 0.30)
    while xv <= x2 - 0.30 + 1e-6:
        c.pad("viali", xv, y, 0.17)
        xv = grid(xv + 0.60)


def write_mag_with_polygons(
    cell: Cell,
    polygons: list[tuple[str, list[tuple[float, float]]]],
    out_mag: Path,
    work_dir: Path,
    erase_boxes: list[tuple[str, float, float, float, float]] | None = None,
) -> None:
    """Write a Magic `.mag` combining flat `Cell` geometry + exact 45-degree `polygon` shapes via Magic."""
    if not polygons and not erase_boxes:
        cell.write(out_mag)
        return
    base_mag = work_dir / f"_{out_mag.stem}_base.mag"
    cell.write(base_mag)
    cmds = [
        "drc off",
        f"load {base_mag.stem}",
        "units microns",
    ]
    for lyr, pts in polygons:
        flat = " ".join(f"{grid(x):.3f} {grid(y):.3f}" for x, y in pts)
        cmds.append(f"polygon {lyr} {flat}")
    for lyr, x1, y1, x2, y2 in (erase_boxes or []):
        cmds.append(f"box {grid(x1):.3f} {grid(y1):.3f} {grid(x2):.3f} {grid(y2):.3f}; erase {lyr}")
    cmds += [f"save {out_mag.stem}", "quit -noprompt"]
    tcl = work_dir / f"_{out_mag.stem}_build.tcl"
    tcl.write_text("\n".join(cmds) + "\n")
    mu.run_magic(tcl, work_dir, timeout=120).need(out_mag.stem)
    built = work_dir / f"{out_mag.stem}.mag"
    if built.resolve() != out_mag.resolve():
        shutil.copy2(built, out_mag)


# ---------------------------------------------------------------------------
# Reusable Sub-Builders (ESD Dual-Diode Array & Stacked M5/M4 T-Coil)
# ---------------------------------------------------------------------------
def add_esd_dual_diode_array(
    c: Cell,
    cache: PdkCache,
    cx_dn: float,
    cx_dp: float,
    cy: float,
    y_vss_s: float,
    y_vss_n: float,
    x_vdd_e: float,
    y_tap_bus: float,
) -> dict[str, Any]:
    """Place 4x(1x50 um) mvndiode (`dn4`) + 4x(1x50 um) mvpdiode (`dp4`) with heavy HBM routing.

    Returns key connection coordinates:
      - `tap_m3_x1`, `tap_m3_x2`, `tap_m3_y` (M3 trunk joining all 8 ESD diode terminals!)
      - `vdd_x`, `vss_y_s`, `vss_y_n`
    """
    dn4 = cache.device(DN_11V, dict(w=1.0, l=50.0, nx=4, ny=1, full_metal=1, vias=1))
    dp4 = cache.device(DP_11V, dict(w=1.0, l=50.0, nx=4, ny=1, full_metal=1, vias=1))

    # Extract relative finger X positions before clearing labels
    dn_xs = sorted(grid(cx_dn + x) for _, x, _, nm in dn4.labels if nm.startswith("D1_"))
    dp_xs = sorted(grid(cx_dp + x) for _, x, _, nm in dp4.labels if nm.startswith("D1_"))
    dn_bb = dn4.bbox()
    dp_bb = dp4.bbox()
    dn4.labels.clear()
    dp4.labels.clear()
    c.include(dn4, dx=cx_dn, dy=cy)
    c.include(dp4, dx=cx_dp, dy=cy)

    # 1. Heavy vertical M1->M2 strapping on every 50-um diode finger (carrying 1.33 A / 4 = 333 mA/finger!)
    #    Keep vertical M2 strictly inside y in [cy-24.2 .. cy+24.2] (well clear of guard rings at +-25.5!)
    y_f1, y_f2 = grid(cy - 23.6), grid(cy + 23.6)
    for fx in dn_xs + dp_xs:
        c.rect("metal2", grid(fx - 0.50), y_f1, grid(fx + 0.50), y_f2)
        via_array(c, "via1", grid(fx - 0.45), grid(y_f1 + 0.3), grid(fx + 0.45), grid(y_f2 - 0.3))

    # 2. Wide M3 ESD TAP bus spanning horizontally across ALL 8 diode fingers (at 3 heights for ultra-low R!)
    #    Main bottom tap trunk at `y_tap_bus` (6.0 um wide M3), plus mid (cy) and upper (cy+16) M3 straps!
    x_f_lo, x_f_hi = grid(dn_xs[0] - 0.60), grid(dp_xs[-1] + 0.60)
    for y_strap, h_strap in ((y_tap_bus, 6.0), (cy, 4.0), (grid(cy + 16.0), 4.0)):
        c.rect("metal3", x_f_lo, grid(y_strap - h_strap / 2.0), x_f_hi, grid(y_strap + h_strap / 2.0))
        for fx in dn_xs + dp_xs:
            via_array(c, "via2", grid(fx - 0.45), grid(y_strap - h_strap / 2.0 + 0.3),
                      grid(fx + 0.45), grid(y_strap + h_strap / 2.0 - 0.3))
    # Tie the 3 horizontal M3 straps together vertically on M3 along the gap between dn4 & dp4!
    x_mid_gap = grid(0.5 * (cx_dn + dn_bb[2] + cx_dp + dp_bb[0]))
    c.rect("metal3", grid(x_mid_gap - 1.2), grid(y_tap_bus - 3.0), grid(x_mid_gap + 1.2), grid(cy + 18.0))

    # 3. Heavy VSS routing: dn4 P+ guard ring (perimeter of dn4) + dp4 outer P+ substrate guard ring!
    #    Inspect dn4/dp4 guard ring coordinates:
    dn_x1, dn_y1, dn_x2, dn_y2 = [grid(v) for v in (cx_dn + dn_bb[0], cy + dn_bb[1], cx_dn + dn_bb[2], cy + dn_bb[3])]
    dp_x1, dp_y1, dp_x2, dp_y2 = [grid(v) for v in (cx_dp + dp_bb[0], cy + dp_bb[1], cx_dp + dp_bb[2], cy + dp_bb[3])]

    # Connect dn4 P+ ring (y ~ dn_y1+0.32 and dn_y2-0.32) to South & North VSS M1/M2/M3/M4 rails!
    for y_vss, y_dn_edge, is_south in ((y_vss_s, grid(dn_y1 + 0.35), True),
                                       (y_vss_n, grid(dn_y2 - 0.35), False)):
        # Keep M1 strictly outside the diode fingers (y_dn_edge is at +-25.51, fingers end at +-25.00 -> >=0.45 um clear!)
        m1_y1, m1_y2 = (grid(y_vss - 1.5), grid(y_dn_edge + 0.15)) if is_south else (grid(y_dn_edge - 0.15), grid(y_vss + 1.5))
        c.rect("metal1", grid(dn_x1), m1_y1, grid(dn_x2), m1_y2)
        c.rect("metal2", grid(dn_x1), grid(y_vss - 1.5), grid(dp_x2), grid(y_vss + 1.5))
        c.rect("metal3", grid(dn_x1), grid(y_vss - 1.5), grid(dp_x2), grid(y_vss + 1.5))
        via_array(c, "via1", grid(dn_x1 + 0.3), grid(y_vss - 1.2), grid(dn_x2 - 0.3), grid(y_vss + 1.2))
        via_array(c, "via2", grid(dn_x1 + 0.3), grid(y_vss - 1.2), grid(dp_x2 - 0.3), grid(y_vss + 1.2))
        # Outer P+ substrate tap around dp4 (strictly outside dp4 N-well!) -> tied to VSS!
        draw_tap_h(c, "psubdiff", grid(dp_x1), grid(dp_x2), y_vss, half_w=0.22, m1_w=0.80)
        via_array(c, "via1", grid(dp_x1 + 0.4), grid(y_vss - 0.35), grid(dp_x2 - 0.4), grid(y_vss + 0.35))

    # Vertical VSS trunk along West side of dn4 (x = dn_x1 - 1.6) connecting South & North VSS rails on M1/M2/M4!
    x_vss_w = grid(dn_x1 - 1.6)
    c.rect("metal1", grid(x_vss_w - 0.8), grid(y_vss_s - 1.5), grid(dn_x1 + 0.55), grid(y_vss_n + 1.5))
    c.rect("metal2", grid(x_vss_w - 1.2), grid(y_vss_s - 1.5), grid(x_vss_w + 1.2), grid(y_vss_n + 1.5))
    via_array(c, "via1", grid(x_vss_w - 0.6), grid(y_vss_s), grid(x_vss_w + 0.4), grid(y_vss_n))
    # Heavy M4 vertical VSS trunk from South perimeter to North perimeter (for GSSG abutment!)
    c.rect("metal4", grid(x_vss_w - 1.5), grid(y_vss_s - 2.0), grid(x_vss_w + 1.5), grid(y_vss_n + 2.0))
    via_array(c, "via3", grid(dn_x1 + 0.4), grid(y_vss_s - 1.2), grid(dn_x2 - 0.4), grid(y_vss_s + 1.2))
    via_array(c, "via3", grid(dn_x1 + 0.4), grid(y_vss_n - 1.2), grid(dn_x2 - 0.4), grid(y_vss_n + 1.2))
    c.rect("metal4", grid(x_vss_w - 1.5), grid(y_vss_s - 1.5), grid(dn_x2), grid(y_vss_s + 1.5))
    c.rect("metal4", grid(x_vss_w - 1.5), grid(y_vss_n - 1.5), grid(dn_x2), grid(y_vss_n + 1.5))

    # 4. Heavy VDD routing: connect dp4 inner N+ well ring (right edge of dp4 N+ ring at dp_x2 - 1.38!)
    #    Let's tap dp4's N+ ring on its East bar (x ~ cx_dp + 5.75? Verify from dp4 mvnsubdiff!)
    nring_rects = dp4.rects.get("mvnsubdiff", [])
    x_nring_e = grid(cx_dp + max(r[2] for r in nring_rects))
    x_nring_in = grid(cx_dp + max(r[0] for r in nring_rects if (r[2] - r[0]) < 1.5))
    y_nring_lo = grid(cy + min(r[1] for r in nring_rects))
    y_nring_hi = grid(cy + max(r[3] for r in nring_rects))
    x_nr_mid = grid(0.5 * (x_nring_in + x_nring_e))
    # Strap East bar of dp4 N+ ring upward via M1->M2->M3->M4 to vertical VDD trunk at `x_vdd_e`!
    c.rect("metal1", grid(x_nr_mid - 0.30), grid(y_nring_lo + 0.5), grid(x_vdd_e + 1.8), grid(y_nring_hi - 0.5))
    c.rect("metal2", grid(x_vdd_e - 1.8), grid(y_vss_s - 2.0), grid(x_vdd_e + 1.8), grid(y_vss_n + 2.0))
    c.rect("metal3", grid(x_vdd_e - 1.8), grid(y_vss_s - 2.0), grid(x_vdd_e + 1.8), grid(y_vss_n + 2.0))
    c.rect("metal4", grid(x_vdd_e - 2.0), grid(y_vss_s - 2.0), grid(x_vdd_e + 2.0), grid(y_vss_n + 2.0))
    via_array(c, "viali", grid(x_nr_mid - 0.18), grid(y_nring_lo + 0.8), grid(x_nr_mid + 0.18), grid(y_nring_hi - 0.8))
    via_array(c, "via1", grid(x_vdd_e - 1.5), grid(y_nring_lo + 1.0), grid(x_vdd_e + 1.5), grid(y_nring_hi - 1.0))
    via_array(c, "via2", grid(x_vdd_e - 1.5), grid(y_nring_lo + 1.0), grid(x_vdd_e + 1.5), grid(y_nring_hi - 1.0))
    via_array(c, "via3", grid(x_vdd_e - 1.5), grid(y_nring_lo + 1.0), grid(x_vdd_e + 1.5), grid(y_nring_hi - 1.0))

    return {
        "tap_x_lo": x_f_lo, "tap_x_hi": x_f_hi, "tap_y": y_tap_bus,
        "vss_x_w": x_vss_w, "vss_y_s": y_vss_s, "vss_y_n": y_vss_n,
        "vdd_x_e": x_vdd_e,
        "dn_bbox": (dn_x1, dn_y1, dn_x2, dn_y2),
        "dp_bbox": (dp_x1, dp_y1, dp_x2, dp_y2),
    }


def add_tcoil_m5m4_structure(
    c: Cell,
    cache: PdkCache,
    tcoil_cfg: dict[str, Any],
    cx: float,
    cy: float,
    cb_w_um: float,
    *,
    include_guard: bool = True,
) -> dict[str, Any]:
    """Draw exact 1:1 openEMS Stacked M5/M4 Bridged T-Coil + North MIM `C_b` cap centered at (cx, cy)."""
    geom = em_tcoil.build_tcoil_geometry(tcoil_cfg)
    # Use 4.4x4.4 um center tap pad (`2x2 via4`, 5.57 um^2 > 2.5 A HBM surge) when inner M5 turn < 5.0 um
    # so met5.2 spacing >= 1.80 um (> 1.60 um rule) is strictly satisfied!
    d5 = float(tcoil_cfg["d5_um"])
    w5 = float(tcoil_cfg["w5_um"])
    s5 = float(tcoil_cfg["s5_um"])
    n5 = float(tcoil_cfg["n5_turns"])
    r5_inner_edge = (d5 / 2.0 - w5 / 2.0 - math.floor(n5) * (w5 + s5)) - w5 / 2.0
    hp_pad = 2.2 if (r5_inner_edge - 3.0) < 1.65 else geom["tap_pad"] / 2.0

    for idx_b, (x0, y0, x1, y1) in enumerate(geom["m5_boxes"]):
        # Shrink center pad box AND the final inner stub to `(0,0)` to 4.4 um width when inner M5 turn < 5.0 um
        # so met5.2 spacing >= 1.80 um (> 1.60 um SKY130A rule) is strictly satisfied!
        if hp_pad < 2.9 and abs(x0 + x1) < 0.2 and abs(y0 + y1) < 0.2 and abs(x1 - x0 - geom["tap_pad"]) < 0.2:
            c.rect("metal5", grid(cx - hp_pad), grid(cy - hp_pad), grid(cx + hp_pad), grid(cy + hp_pad))
        elif hp_pad < 2.9 and idx_b == len(geom["m5_boxes"]) - 2 and abs(y0 + y1) < 0.2 and (y1 - y0) > 4.5:
            # Trim BOTH width (y in [-hp_pad..+hp_pad]) and center-end overhang (x0=-hp_pad) so West/North M5 gap >= 1.80 um!
            c.rect("metal5", grid(cx + max(x0, -hp_pad)), grid(cy - hp_pad), grid(cx + min(x1, hp_pad) if x1 < 4.0 else x1), grid(cy + hp_pad))
        else:
            c.rect("metal5", grid(cx + x0), grid(cy + y0), grid(cx + x1), grid(cy + y1))
    for x0, y0, x1, y1 in geom["m4_boxes"]:
        c.rect("metal4", grid(cx + x0), grid(cy + y0), grid(cx + x1), grid(cy + y1))
    for x0, y0, x1, y1 in geom["m3_boxes"]:
        c.rect("metal3", grid(cx + x0), grid(cy + y0), grid(cx + x1), grid(cy + y1))

    # Optional M4||M3 low-R stitching on Lb (halves Rb while keeping >= 2.0 um M3 clearance from South M3 tap bar!)
    n_v3_stitch = 0
    if tcoil_cfg.get("stitch_m43", False):
        ko_x1, ko_x2, ko_y2 = -5.2, +5.2, +5.2
        w4_full = float(tcoil_cfg["w4_um"])
        for x0, y0, x1, y1 in geom["m4_boxes"]:
            if abs(x0 + x1) < 0.2 and abs(y0 + y1) < 0.2 and (x1 - x0) <= 6.5:
                continue
            pieces = []
            if y0 >= ko_y2 or x1 <= ko_x1 or x0 >= ko_x2:
                pieces.append((x0, y0, x1, y1))
            else:
                if x0 < ko_x1:
                    pieces.append((x0, y0, min(x1, ko_x1), y1))
                if x1 > ko_x2:
                    pieces.append((max(x0, ko_x2), y0, x1, y1))
                if y1 > ko_y2 and x0 >= ko_x1 and x1 <= ko_x2:
                    pieces.append((x0, max(y0, ko_y2), x1, y1))
            for px0, py0, px1, py1 in pieces:
                dx_p, dy_p = px1 - px0, py1 - py0
                if dx_p >= 1.2 and dy_p >= 1.2:
                    c.rect("metal3", grid(cx + px0), grid(cy + py0), grid(cx + px1), grid(cy + py1))
                    # Inset via3 by full trace width w4 + 0.6 um from 90-deg corners to guarantee ZERO corner via overlaps!
                    if dx_p >= dy_p:
                        vx0, vx1 = px0 + w4_full + 0.6, px1 - w4_full - 0.6
                        vy0, vy1 = py0 + 0.50, py1 - 0.50
                    else:
                        vx0, vx1 = px0 + 0.50, px1 - 0.50
                        vy0, vy1 = py0 + w4_full + 0.6, py1 - w4_full - 0.6
                    if (vx1 - vx0) >= 0.8 and (vy1 - vy0) >= 0.8 and max(abs(0.5*(vx0+vx1)), abs(0.5*(vy0+vy1))) > 6.5:
                        n_v3_stitch += via_array(c, "via3", grid(cx + vx0), grid(cy + vy0), grid(cx + vx1), grid(cy + vy1))

    # Center TAP: via4 (M5<->M4) + dense via3 (M4<->M3) strictly inside hp_pad!
    n_v4 = via_array(c, "via4", grid(cx - hp_pad), grid(cy - hp_pad), grid(cx + hp_pad), grid(cy + hp_pad))
    n_v3 = via_array(c, "via3", grid(cx - hp_pad + 0.3), grid(cy - hp_pad + 0.3), grid(cx + hp_pad - 0.3), grid(cy + hp_pad - 0.3))

    # Explicit MIM Bridge Cap `C_b` placed cleanly North of M5 coil (`>= 4.0 um` M5/M4 clearance!)
    # C_b bridges West `pad` (M5->via4->M4->M3 bottom plate C2) to East `core` (M4 top plate C1)!
    d5 = float(tcoil_cfg["d5_um"])
    xp = geom["x_port_in"]
    ys = geom["y_port_s"]
    cmim = cache.device(MIM1, dict(w=grid(cb_w_um), l=grid(cb_w_um), nx=1, ny=1))
    c1_rel = cmim.pins("C1")[0]   # top plate (M4)
    c2_rel = cmim.pins("C2")[0]   # bottom plate (M3 -> via3 -> M4)
    cb_bb = cmim.bbox()
    cmim.labels.clear()
    cy_cb = grid(cy + d5 / 2.0 + 3.0 - cb_bb[1])
    c.include(cmim, dx=cx, dy=cy_cb)

    c1x, c1y = grid(cx + c1_rel[0]), grid(cy_cb + c1_rel[1])
    c2x, c2y = grid(cx + c2_rel[0]), grid(cy_cb + c2_rel[1])

    # Route C1 (top plate M4) West -> via4 up to M5 -> South to PAD lead (`cx - xp`, `cy`)!
    # Wait: check which side C1 vs C2 is on (`c1_rel[0] = -0.88`, `c2_rel[0] = +2.57`!)
    # C1 is on the WEST (-0.88) on M4 -> route West to `cx - xp` -> via4 -> M5 South to `(cx - xp, cy)` (PAD)!
    # C2 is on the EAST (+2.57) on M4 (via3 already on C2!) -> route East to `cx + xp` -> M4 South to `(cx + xp, cy)` (CORE)!
    x_pad_stub = grid(cx - xp)
    x_core_stub = grid(cx + xp)
    # West bridge (C1 -> PAD): M4 horizontal from c1x to x_pad_stub (staying clear of M4 coil since cy_cb >> d4/2!)
    c.rect("metal4", grid(x_pad_stub - 1.0), grid(c1y - 1.0), grid(c1x + 0.5), grid(c1y + 1.0))
    c.rect("metal5", grid(x_pad_stub - 1.5), grid(cy), grid(x_pad_stub + 1.5), grid(c1y + 1.2))
    via4_pad(c, x_pad_stub, c1y)

    # East bridge (C2 -> CORE): M4 horizontal from c2x to x_core_stub, then South to `(x_core_stub, cy)` (CORE)!
    c.rect("metal4", grid(c2x - 0.5), grid(c2y - 0.8), grid(x_core_stub + 0.8), grid(c2y + 0.8))
    c.rect("metal4", grid(x_core_stub - 0.8), grid(cy), grid(x_core_stub + 0.8), grid(c2y + 0.8))

    # Open-slotted P+ substrate guard ring (broken at South for TAP & North-West -> ZERO eddy loop!)
    y_top = grid(cy_cb + cb_bb[3] + 2.0)
    y_bot = grid(cy + ys - 2.0)
    x_l = grid(cx - xp - 2.5)
    x_r = grid(cx + xp + 2.5)
    if include_guard:
        gw = 1.40
        segs_g = [
            (x_l, y_bot, x_l, grid(y_top - 8.0)),          # West bar (open at NW!)
            (x_r, y_bot, x_r, y_top),                      # East bar
            (grid(x_l + 8.0), y_top, x_r, y_top),          # North bar (open at NW!)
            (x_l, y_bot, grid(cx - 5.5), y_bot),           # South-West bar (open at South TAP!)
            (grid(cx + 5.5), y_bot, x_r, y_bot),           # South-East bar
        ]
        for gx1, gy1, gx2, gy2 in segs_g:
            xlo, xhi = min(gx1, gx2) - gw / 2.0, max(gx1, gx2) + gw / 2.0
            ylo, yhi = min(gy1, gy2) - gw / 2.0, max(gy1, gy2) + gw / 2.0
            for lyr in ("psubdiff", "locali", "metal1"):
                c.rect(lyr, grid(xlo), grid(ylo), grid(xhi), grid(yhi))
            if abs(gx1 - gx2) < 1e-6:
                yv = grid(min(gy1, gy2) + 0.8)
                while yv <= max(gy1, gy2) - 0.8 + 1e-6:
                    c.pad("psubdiffcont", gx1, yv, 0.17)
                    c.pad("viali", gx1, yv, 0.17)
                    yv = grid(yv + 1.6)
            else:
                xv = grid(min(gx1, gx2) + 0.8)
                while xv <= max(gx1, gx2) - 0.8 + 1e-6:
                    c.pad("psubdiffcont", xv, gy1, 0.17)
                    c.pad("viali", xv, gy1, 0.17)
                    xv = grid(xv + 1.6)

    return {
        "pad_xy": (x_pad_stub, cy),
        "core_xy": (x_core_stub, cy),
        "tap_xy": (cx, grid(cy + ys)),
        "sub_xy": (x_l, grid(cy - 10.0)),
        "via4_center": n_v4,
        "via3_center": n_v3,
        "cb_w_um": grid(cb_w_um),
        "cb_est_ff": round(2.0 * cb_w_um * cb_w_um + 0.19 * 4.0 * cb_w_um, 2),
        "y_top": y_top,
        "y_bot": y_bot,
        "x_l": x_l,
        "x_r": x_r,
    }


# ---------------------------------------------------------------------------
# CELL 1: `serdes_5g_hs_pad_esd_pdk` (60x60 Oct Pad + 4x(1x50) Dual-Diode ESD)
# ---------------------------------------------------------------------------
def build_hs_pad_esd_pdk(cache: PdkCache, work_dir: Path) -> tuple[Path, Path, dict[str, Any]]:
    cname = "serdes_5g_hs_pad_esd_pdk"
    c = Cell()
    # Octagonal 60x60 M5 bondpad centered at (30, 0), glass 54x54, fillblock 64x64 underneath
    cx_pad, cy_pad = 30.0, 0.0
    c.rect("fillblock", -2.0, -32.0, 62.0, +32.0)
    polys = [
        ("metal5", oct_pts(60.0, cx_pad, cy_pad)),
        ("glass",  oct_pts(54.0, cx_pad, cy_pad)),
    ]

    # Dual-diode ESD array directly East of bondpad (`x = 68..104`, flush with 60 um height!)
    esd = add_esd_dual_diode_array(
        c, cache,
        cx_dn=76.0, cx_dp=92.0, cy=0.0,
        y_vss_s=-28.5, y_vss_n=+28.5,
        x_vdd_e=101.5, y_tap_bus=-16.0,
    )

    # Connect East edge of octagonal M5 bondpad (`x=60, y in [-12..+12]`) -> wide M5/M4/M3 ESD bus -> diode TAP!
    # Place M5->via4->M4->via3->M3 landing pad at x in [62..67], y in [-10..+10] (well clear of VSS at x=68.4!)
    # Wait: check `vss_x_w = dn_x1 - 1.6 = 70.0 - 1.6 = 68.4` (`x in [66.9..69.9]` on M4)!
    # So cross OVER `vss_x_w` (which is on M1/M2/M4? Wait: don't clash on M4!).
    # Look! On `esd`, the diode `tap` trunk is on **M3** at `y = -16, 0, +16`, while `vss_x_w` is on M1/M2/M4 (NOT M3 in the middle!)!
    # CHECK THAT! `add_esd_dual_diode_array` did NOT put M3 on `vss_x_w` between `y_vss_s+1.5` and `y_vss_n-1.5`!
    # So M5 from pad (`x=59..65, y in [-8..+8]`) drops via `via4` -> M4 (`x=60..65`) -> `via3` -> wide `M3` (`x=60..72, y in [-3..+3]` and `[-19..-13]`) cleanly UNDER M4 `vss_x_w` directly into the M3 diode TAP bus!
    c.rect("metal5", 58.0, -8.0, 65.5, +8.0)
    c.rect("metal4", 60.5, -8.0, 65.5, +8.0)
    c.rect("metal3", 60.5, -19.0, 65.8, +8.2)
    c.rect("metal3", 60.5, -19.0, esd["tap_x_lo"] + 1.0, -13.0)
    c.rect("metal3", 60.5, -2.0,  esd["tap_x_lo"] + 1.0, +2.0)
    via_array(c, "via4", 60.8, -7.8, 65.2, +7.8)
    via_array(c, "via3", 60.9, -7.6, 65.1, +7.6)

    # 100% Perimeter Ports: `pad` (West M5), `vss` (South/North M4), `vdd` (East M4)
    c.port("pad", "metal5", 1.5, 0.0)
    c.port("vss", "metal4", esd["vss_x_w"], grid(esd["vss_y_s"] - 1.5))
    c.port("vdd", "metal4", esd["vdd_x_e"], 0.0)

    mag_path = work_dir / f"{cname}.mag"
    write_mag_with_polygons(c, polys, mag_path, work_dir)

    # Exact LVS reference matching Magic's `ext2spice lvs` diode unit convention (area=5e13, perim=1.02e8)
    ref_path = work_dir / f"{cname}_ref.spice"
    ref_lines = [
        f"* Exact LVS reference for {cname} (4x 1x50 um mvndiode + 4x 1x50 um mvpdiode)",
        f".subckt {cname} pad vdd vss",
    ]
    for i in range(4):
        ref_lines.append(f"Xdn{i} vss pad sky130_fd_pr__diode_pw2nd_11v0 perim=1.02e+08 area=5e+13")
        ref_lines.append(f"Xdp{i} pad vdd sky130_fd_pr__diode_pd2nw_11v0 perim=1.02e+08 area=5e+13")
    ref_lines += [f".ends {cname}", ""]
    ref_path.write_text("\n".join(ref_lines))
    return mag_path, ref_path, {"esd": esd, "pad_d_um": 60.0, "glass_d_um": 54.0}


# ---------------------------------------------------------------------------
# CELL 2: `serdes_5g_tcoil_m5m4_pdk` (openEMS-matched M5/M4 T-Coil + MIM Cb)
# ---------------------------------------------------------------------------
def build_tcoil_pdk(cache: PdkCache, tcoil_cfg: dict[str, Any], cb_w_um: float, work_dir: Path) -> tuple[Path, Path, Path, dict[str, Any]]:
    cname = "serdes_5g_tcoil_m5m4_pdk"
    c = Cell()
    info = add_tcoil_m5m4_structure(c, cache, tcoil_cfg, cx=0.0, cy=0.0, cb_w_um=cb_w_um, include_guard=True)

    # 100% Perimeter Ports: pad (West M5), core (East M4), tap (South M3), sub (West M1)
    c.port("pad",  "metal5", info["pad_xy"][0], info["pad_xy"][1])
    c.port("core", "metal4", info["core_xy"][0], info["core_xy"][1])
    c.port("tap",  "metal3", info["tap_xy"][0], info["tap_xy"][1])
    c.port("sub",  "metal1", info["sub_xy"][0], info["sub_xy"][1])

    mag_path = work_dir / f"{cname}.mag"
    c.write(mag_path)

    # Diagnostic open-center-via cell (erases ONLY the center via4/via3 pillar) so Magic CPEX + Netgen LVS
    # independently verify MIM bridge cap `C_b` (`pad <-> core`) AND separate La/Lb/TAP/sub capacitances!
    c_lvs_open = Cell()
    c_lvs_open.rects = {k: list(v) for k, v in c.rects.items()}
    c_lvs_open.labels = [lb for lb in c.labels if lb[3] in ("pad", "core")]
    open_mag = work_dir / f"{cname}_open_diag.mag"
    write_mag_with_polygons(
        c_lvs_open, [], open_mag, work_dir,
        erase_boxes=[("via4", -3.2, -3.2, +3.2, +3.2), ("via3", -3.2, -3.2, +3.2, +3.2)],
    )
    open_ref = work_dir / f"{cname}_open_diag_ref.spice"
    open_ref.write_text(
        f"* Open-tap LVS reference for {cname} (verifies exact MIM bridge cap Cb between pad & core)\n"
        f".subckt {cname}_open_diag pad core\n"
        f"Xcb pad core sky130_fd_pr__cap_mim_m3_1 l={grid(cb_w_um):.3f} w={grid(cb_w_um):.3f}\n"
        f".ends {cname}_open_diag\n"
    )
    return mag_path, open_mag, open_ref, info


# ---------------------------------------------------------------------------
# CELL 3: `serdes_5g_esd_clamp_1v8_pdk` (1.8 V Active RC BigFET Clamp, M5=0%)
# ---------------------------------------------------------------------------
def build_esd_clamp_pdk(cache: PdkCache, work_dir: Path) -> tuple[Path, Path, dict[str, Any]]:
    cname = "serdes_5g_esd_clamp_1v8_pdk"
    c = Cell()

    # Horizontal low-profile floorplan (~99 x 61.5 um, M5 = 0.0%!):
    #   Left Bay   [x = 0..42]  : R_rc (4x 48 um res_high_po_0p35 = ~1.1 MOhm) + C_rc (8x 10/4 nfet)
    #                             + 2x(20x20 um) linear MIM cap stacked on M3/M4 (zero extra area!) + 3-stage trigger
    #   Right Bay  [x = 45..99] : 6x BigFET banks (3 cols x 2 rows of 15f x 20/0.18 nfet = 1800 um!)

    # --- 1. Left-West: R_rc = 4x res_high_po_0p35 l=48.0 (bbox 4.50 x 53.82 um) centered at (3.5, 27.2) ---
    cx_r, cy_r = 3.5, 27.2
    r4 = cache.device(R_0P35, dict(l=48.0, nx=4, m=1, guard=1))
    r1_pts = [tuple(grid(v) for v in (cx_r + r4.pins(f"R1_{i}")[0][0], cy_r + r4.pins(f"R1_{i}")[0][1])) for i in range(4)]
    r2_pts = [tuple(grid(v) for v in (cx_r + r4.pins(f"R2_{i}")[0][0], cy_r + r4.pins(f"R2_{i}")[0][1])) for i in range(4)]
    rb_pt = (grid(cx_r + r4.pins("B")[0][0]), grid(cy_r + r4.pins("B")[0][1]))
    r4.labels.clear()
    c.include(r4, dx=cx_r, dy=cy_r)

    # Wire 4 resistor stripes in series (serpentine: R1_0=vdd -> R2_0--R2_1 -> R1_1--R1_2 -> R2_2--R2_3 -> R1_3=rc_mid)
    for pt in r1_pts + r2_pts:
        viali_pad(c, pt[0], pt[1])
    c.wire("metal1", [r2_pts[0], r2_pts[1]], 0.34)
    c.wire("metal1", [r1_pts[1], r1_pts[2]], 0.34)
    c.wire("metal1", [r2_pts[2], r2_pts[3]], 0.34)
    # Tie R_rc guard ring body to VSS rail
    viali_pad(c, rb_pt[0], rb_pt[1])
    via1_pad(c, rb_pt[0], rb_pt[1])

    # --- 2. Left-East Upper: C_rc MOS-cap = 2x(nf=4, w=10.0, l=4.0) nfet_01v8 = 8 parallel 10/4 FETs ---
    mc, ic = cache.build_mos(N_STD, 10.0, 4.0, 4, False)
    cx_cap = 29.0
    cy_c1, cy_c2 = 31.5, 45.5
    for cy_ci in (cy_c1, cy_c2):
        c.include(mc, dx=cx_cap, dy=cy_ci)
        for sx in ic["all_sd_xs"]:
            xs = grid(cx_cap + sx)
            for vy in (cy_ci - 4.0, cy_ci, cy_ci + 4.0):
                viali_pad(c, xs, vy)
            c.rect("metal1", grid(xs - 0.18), grid(cy_ci - 4.4), grid(xs + 0.18), grid(cy_ci + 4.4))
        c.rect("metal1", grid(cx_cap + ic["all_sd_xs"][0] - 0.2), grid(cy_ci - 0.35),
               grid(cx_cap + ic["all_sd_xs"][-1] + 0.2), grid(cy_ci + 0.35))
        via1_pad(c, grid(cx_cap + ic["all_sd_xs"][0]), cy_ci)
        via1_pad(c, grid(cx_cap + ic["all_sd_xs"][-1]), cy_ci)
        y_gcap = grid(cy_ci - 5.85)
        for gx in ic["g_xs"]:
            xg = grid(cx_cap + gx)
            c.rect("poly", grid(xg - 0.20), grid(y_gcap - 0.15), grid(xg + 0.20), grid(cy_ci + ic["poly_y1"] + 0.15))
            poly_cont_pad(c, xg, y_gcap)
            viali_pad(c, xg, y_gcap)
        c.wire("metal1", [(grid(cx_cap + ic["g_xs"][0]), y_gcap), (grid(cx_cap + ic["g_xs"][-1]), y_gcap)], 0.30)

    draw_tap_h(c, "psubdiff", grid(cx_cap - 9.0), grid(cx_cap + 9.0), 37.80, half_w=0.20, m1_w=0.44)
    via1_pad(c, grid(cx_cap - 8.5), 37.80)
    via1_pad(c, grid(cx_cap + 8.5), 37.80)

    # Connect `rc_mid`: R1_3 -> both C_rc gate buses -> Stage 1 input! (x_rc_bus=18.2 strictly clear of M2 VDD tap at x>=20.0!)
    x_rc_bus = 18.200
    y_gcap1, y_gcap2 = grid(cy_c1 - 5.85), grid(cy_c2 - 5.85)
    via1_pad(c, r1_pts[3][0], r1_pts[3][1])
    via1_pad(c, grid(cx_cap + ic["g_xs"][0]), y_gcap1)
    via1_pad(c, grid(cx_cap + ic["g_xs"][0]), y_gcap2)
    c.wire("metal2", [r1_pts[3], (8.1, r1_pts[3][1]), (8.1, y_gcap2), (grid(cx_cap + ic["g_xs"][0]), y_gcap2)], 0.36)
    c.wire("metal2", [(x_rc_bus, y_gcap1), (x_rc_bus, y_gcap2)], 0.36)
    c.wire("metal2", [(x_rc_bus, y_gcap1), (grid(cx_cap + ic["g_xs"][0]), y_gcap1)], 0.36)
    c.wire("metal2", [(x_rc_bus, y_gcap2), (grid(cx_cap + ic["g_xs"][0]), y_gcap2)], 0.36)

    # --- 2B. Stacked 2x(20x20 um) Linear MIM Capacitors on M3/M4 over Left Bay (0% extra silicon area, M5=0%!) ---
    cm20 = cache.device(MIM1, dict(w=20.0, l=20.0, nx=1, ny=1))
    c1_m = cm20.pins("C1")[0]   # top plate (M4, x_rel=-0.88)
    c2_m = cm20.pins("C2")[0]   # bottom plate (M3->via3->M4, x_rel=+10.82)
    cm20.labels.clear()
    cx_mim = 21.5
    for cy_m in (14.5, 38.0):
        c.include(cm20, dx=cx_mim, dy=cy_m)
        # Top plate C1 (M4) -> West to x=8.1 (>=1.4 um clear of cm20 M3 bottom plate at x>=10.42!) -> via3 -> M3 -> via2 -> M2 `rc_mid`!
        c.rect("metal4", 7.2, grid(cy_m - 1.0), grid(cx_mim + c1_m[0] + 0.5), grid(cy_m + 1.0))
        c.rect("metal3", 7.2, grid(cy_m - 1.0), 9.0, grid(cy_m + 1.0))
        c.rect("metal2", 7.2, grid(cy_m - 1.0), 9.0, grid(cy_m + 1.0))
        via_array(c, "via3", 7.5, grid(cy_m - 0.7), 8.7, grid(cy_m + 0.7))
        via_array(c, "via2", 7.5, grid(cy_m - 0.7), 8.7, grid(cy_m + 0.7))
    # Tie lower MIM C1 (8.1, 14.5) to upper MIM C1 (8.1, 38.0) -> connects directly to M2 `rc_mid` at (8.1, y_gcap2)!
    c.wire("metal2", [(8.1, 14.5), (8.1, y_gcap2)], 0.56)
    # Tie both MIM bottom plates C2 (East M4 at x = cx_mim + 10.82 = 32.32) down to South VSS M4 rail (y=-2.0)!
    x_mim_vss = grid(cx_mim + c2_m[0])
    c.rect("metal4", grid(x_mim_vss - 0.8), -3.5, grid(x_mim_vss + 0.8), 40.0)

    # --- 3. Left-East Lower (`y = 4..24`): 3-Stage Skewed Trigger Inverters ---
    # Shared N-well for PMOS (y in [14.0..24.5], x in [19.0..42.0]) with >=1.0 um margin!
    c.rect("nwell", 19.0, 14.0, 42.0, 24.5)
    draw_tap_h(c, "nsubdiff", 19.5, 41.5, 23.2, half_w=0.22, m1_w=0.50)   # VDD well tap
    draw_tap_h(c, "psubdiff", 19.5, 41.5, 4.5,  half_w=0.22, m1_w=0.50)   # VSS sub tap
    via1_pad(c, 20.5, 23.2); via1_pad(c, 31.0, 23.2); via1_pad(c, 40.5, 23.2)
    via1_pad(c, 20.5, 4.5);  via1_pad(c, 31.0, 4.5);  via1_pad(c, 40.5, 4.5)

    # Stage 1 (x=21.8): Xp1 (2.0/0.50 nf=1) + Xn1 (2.0/0.18 nf=1)
    # Stage 2 (x=26.8): Xp2 (2.0/0.18 nf=4) + Xn2 (4.0/0.18 nf=4)
    # Stage 3 (x=35.8): Xp3 (4.0/0.18 nf=16) + Xn3 (4.0/0.18 nf=6)
    y_n_tr, y_p_tr = 9.0, 18.5
    stages = [
        ("s1", 21.8, (2.0, 0.50, 1), (2.0, 0.18, 1)),
        ("s2", 26.8, (2.0, 0.18, 4), (4.0, 0.18, 4)),
        ("s3", 35.8, (4.0, 0.18, 16), (4.0, 0.18, 6)),
    ]
    st_nodes: dict[str, dict[str, tuple[float, float]]] = {}
    for sname, sx, (wp, lp, nfp), (wn, ln, nfn) in stages:
        mp, ip = cache.build_mos(P_STD, wp, lp, nfp, True)
        mn, in_ = cache.build_mos(N_STD, wn, ln, nfn, False)
        c.include(mp, dx=sx, dy=y_p_tr)
        c.include(mn, dx=sx, dy=y_n_tr)

        # Connect gates of P and N cleanly to common vertical/horizontal poly bar at y_g = 13.0
        y_gp = grid(y_p_tr + ip["poly_y1"] - 0.30)
        y_gn = grid(y_n_tr + in_["poly_y2"] + 0.30)
        # Gate poly straps
        for gx in ip["g_xs"]:
            c.rect("poly", grid(sx + gx - lp / 2.0), grid(y_gp - 0.10), grid(sx + gx + lp / 2.0), grid(y_p_tr + ip["poly_y1"] + 0.10))
        c.rect("poly", grid(sx + ip["g_xs"][0] - lp / 2.0), grid(y_gp - 0.10), grid(sx + ip["g_xs"][-1] + lp / 2.0), grid(y_gp + 0.15))
        xg_p = grid(sx + ip["g_xs"][0])
        poly_cont_pad(c, xg_p, grid(y_gp - 0.25))
        viali_pad(c, xg_p, grid(y_gp - 0.25))

        for gx in in_["g_xs"]:
            c.rect("poly", grid(sx + gx - ln / 2.0), grid(y_n_tr + in_["poly_y2"] - 0.10), grid(sx + gx + ln / 2.0), grid(y_gn + 0.10))
        c.rect("poly", grid(sx + in_["g_xs"][0] - ln / 2.0), grid(y_gn - 0.15), grid(sx + in_["g_xs"][-1] + ln / 2.0), grid(y_gn + 0.10))
        xg_n = grid(sx + in_["g_xs"][0])
        poly_cont_pad(c, xg_n, grid(y_gn + 0.25))
        viali_pad(c, xg_n, grid(y_gn + 0.25))
        # Join P-gate and N-gate on M1
        y_gmid = grid(0.5 * (y_gp - 0.25 + y_gn + 0.25))
        c.wire("metal1", [(xg_p, grid(y_gp - 0.25)), (xg_p, y_gmid), (xg_n, y_gmid), (xg_n, grid(y_gn + 0.25))], 0.24)
        via1_pad(c, xg_n, y_gmid)

        # Sources: PMOS -> VDD (23.2), NMOS -> VSS (4.5) on M1
        for xrel in ip["s_xs"]:
            xa = grid(sx + xrel)
            for vy in (y_p_tr - wp * 0.28, y_p_tr + wp * 0.28):
                viali_pad(c, xa, grid(vy))
            c.rect("metal1", grid(xa - 0.14), grid(y_p_tr - wp * 0.35), grid(xa + 0.14), 23.4)
        for xrel in in_["s_xs"]:
            xa = grid(sx + xrel)
            for vy in (y_n_tr - wn * 0.28, y_n_tr + wn * 0.28):
                viali_pad(c, xa, grid(vy))
            c.rect("metal1", grid(xa - 0.14), 4.3, grid(xa + 0.14), grid(y_n_tr + wn * 0.35))

        # Drains: collect PMOS drains & NMOS drains on M2 horizontal straps and join vertically on M2!
        y_dp_bus = grid(y_p_tr - wp * 0.15)
        y_dn_bus = grid(y_n_tr + wn * 0.15)
        for xrel in ip["d_xs"]:
            xa = grid(sx + xrel)
            viali_pad(c, xa, y_dp_bus)
            via1_pad(c, xa, y_dp_bus)
        for xrel in in_["d_xs"]:
            xa = grid(sx + xrel)
            viali_pad(c, xa, y_dn_bus)
            via1_pad(c, xa, y_dn_bus)
        xdp_l, xdp_r = grid(sx + ip["d_xs"][0]), grid(sx + ip["d_xs"][-1])
        xdn_l, xdn_r = grid(sx + in_["d_xs"][0]), grid(sx + in_["d_xs"][-1])
        x_out = grid(max(xdp_r, xdn_r) + 0.65)
        c.wire("metal2", [(xdp_l, y_dp_bus), (x_out, y_dp_bus), (x_out, y_dn_bus), (xdn_l, y_dn_bus)], 0.32)
        st_nodes[sname] = {"in": (xg_n, y_gmid), "out": (x_out, grid(0.5 * (y_dp_bus + y_dn_bus)))}

    # Wire trigger chain on M2: rc_mid -> s1.in, s1.out -> s2.in, s2.out -> s3.in, s3.out -> gate_big!
    c.wire("metal2", [(x_rc_bus, y_gcap1), (x_rc_bus, st_nodes["s1"]["in"][1]), st_nodes["s1"]["in"]], 0.32)
    c.wire("metal2", [st_nodes["s1"]["out"], (st_nodes["s1"]["out"][0], st_nodes["s2"]["in"][1]), st_nodes["s2"]["in"]], 0.32)
    c.wire("metal2", [st_nodes["s2"]["out"], (st_nodes["s2"]["out"][0], st_nodes["s3"]["in"][1]), st_nodes["s3"]["in"]], 0.32)

    # --- 4. Right Bay (`x = 45..102`, `y = 1..54`): 6x BigFET Banks (3 cols x 2 rows of 15f x 20/0.18 = 1800 um!) ---
    mbig, ibig = cache.build_mos(N_STD, 20.0, 0.18, 15, False)
    big_cols = [53.0, 71.0, 89.0]
    big_rows = [13.5, 39.5]
    y_gate_bus = 26.5  # clean 6.0 um central corridor between Row 0 (diff top 23.5) and Row 1 (diff bot 29.5)!

    # Substrate taps framing South/North of BigFET bay (2.0 um clear of active diff!) + vertical taps between columns!
    for yt in (1.5, 51.5):
        draw_tap_h(c, "psubdiff", 44.5, 97.5, yt, half_w=0.22, m1_w=0.60)
        c.rect("metal2", 44.5, grid(yt - 0.35), 97.5, grid(yt + 0.35))
        via_array(c, "via1", 45.0, grid(yt - 0.25), 97.0, grid(yt + 0.25))
    # Vertical substrate taps between columns (`x = 44.5, 62.0, 80.0, 97.5` -> max tap dist = 4.5 um!)
    # Keep vertical psubdiffcont inside [2.1..50.9] (>=0.4 um clear of horizontal tap contacts at 1.5 & 51.5 -> licon.2=0!)
    for xt in (44.5, 62.0, 80.0, 97.5):
        c.rect("psubdiff", grid(xt - 0.22), 1.3, grid(xt + 0.22), 51.7)
        c.rect("locali",   grid(xt - 0.12), 1.3, grid(xt + 0.12), 51.7)
        c.rect("psubdiffcont", grid(xt - 0.085), 2.1, grid(xt + 0.085), 50.9)
        c.rect("metal1",   grid(xt - 0.24), 1.3, grid(xt + 0.24), 51.7)
        yv = 2.5
        while yv <= 50.5 + 1e-6:
            c.pad("viali", xt, grid(yv), 0.17)
            yv = grid(yv + 1.0)

    for col_i, bx in enumerate(big_cols):
        for row_i, by in enumerate(big_rows):
            c.include(mbig, dx=bx, dy=by)
            # Connect all 15 poly gates into clean 6.0 um central corridor (`y_pg = 24.4` / `28.6`, 0.9 um clear of diff!)
            y_pg = grid(by + ibig["poly_y2"] + 0.75) if row_i == 0 else grid(by + ibig["poly_y1"] - 0.75)
            for gx in ibig["g_xs"]:
                xg = grid(bx + gx)
                if row_i == 0:
                    c.rect("poly", grid(xg - 0.09), grid(by + ibig["poly_y2"] - 0.05), grid(xg + 0.09), grid(y_pg + 0.15))
                else:
                    c.rect("poly", grid(xg - 0.09), grid(y_pg - 0.15), grid(xg + 0.09), grid(by + ibig["poly_y1"] + 0.05))
            c.rect("poly", grid(bx + ibig["g_xs"][0] - 0.09), grid(y_pg - 0.15),
                   grid(bx + ibig["g_xs"][-1] + 0.09), grid(y_pg + 0.15))
            c.rect("metal2", grid(bx + ibig["g_xs"][0] - 0.30), grid(y_pg - 0.24),
                   grid(bx + ibig["g_xs"][-1] + 0.30), grid(y_pg + 0.24))
            for gx in ibig["g_xs"][::3]:
                xg = grid(bx + gx)
                poly_cont_pad(c, xg, y_pg)
                viali_pad(c, xg, y_pg)
                c.pad("via1", xg, y_pg, 0.26)
                c.pad("metal1", xg, y_pg, 0.34)
            c.wire("metal2", [(bx, y_pg), (bx, y_gate_bus)], 0.56)

            # Interleaved Source (VSS) & Drain (VDD) M1 vertical fingers -> via1 INSIDE wide M2/M3 horizontal straps!
            for sx in ibig["s_xs"]:
                xs = grid(bx + sx)
                c.rect("metal1", grid(xs - 0.13), grid(by - 9.6), grid(xs + 0.13), grid(by + 9.6))
                for vy in (-8.4, -5.6, -2.8, 0.0, +2.8, +5.6, +8.4):
                    viali_pad(c, xs, grid(by + vy))
                for yoff in (-7.5, -1.5, +4.5):
                    c.pad("metal1", xs, grid(by + yoff), 0.34, 0.42)
                    c.pad("via1", xs, grid(by + yoff), 0.26)
            for dx in ibig["d_xs"]:
                xd = grid(bx + dx)
                c.rect("metal1", grid(xd - 0.13), grid(by - 9.6), grid(xd + 0.13), grid(by + 9.6))
                for vy in (-8.4, -5.6, -2.8, 0.0, +2.8, +5.6, +8.4):
                    viali_pad(c, xd, grid(by + vy))
                for yoff in (-4.5, +1.5, +7.5):
                    c.pad("metal1", xd, grid(by + yoff), 0.34, 0.42)
                    c.pad("via1", xd, grid(by + yoff), 0.26)

            x_lo, x_hi = grid(bx + ibig["all_sd_xs"][0] - 0.50), grid(bx + ibig["all_sd_xs"][-1] + 0.50)
            for yoff in (-7.5, -1.5, +4.5, -4.5, +1.5, +7.5):
                yc = grid(by + yoff)
                c.rect("metal2", x_lo, grid(yc - 0.65), x_hi, grid(yc + 0.65))
                c.rect("metal3", x_lo, grid(yc - 0.65), x_hi, grid(yc + 0.65))
                via_array(c, "via2", grid(x_lo + 0.35), grid(yc - 0.45), grid(x_hi - 0.35), grid(yc + 0.45))

    # Connect Stage 3 output (`s3.out`) to central BigFET `gate_big` bus (`y_gate_bus = 26.5`) on M2!
    c.wire("metal2", [st_nodes["s3"]["out"], (43.2, st_nodes["s3"]["out"][1]), (43.2, y_gate_bus), (big_cols[-1], y_gate_bus)], 0.60)

    # --- 5. Heavy Interleaved M4 Vertical VDD / VSS Surge Trunks (0% M5!) ---
    # North VDD M4 rail at y=55.5 ([53.5..57.5]); South VSS M4 rail at y=-2.0 ([-4.0..0.0])!
    y_vdd_n, y_vss_s = 55.5, -2.0
    c.rect("metal4", 0.0, grid(y_vdd_n - 2.0), 99.0, grid(y_vdd_n + 2.0))   # North VDD perimeter rail
    c.rect("metal4", 0.0, grid(y_vss_s - 2.0), 99.0, grid(y_vss_s + 2.0))   # South VSS perimeter rail

    for bx in big_cols:
        x_vd, x_vs = grid(bx - 3.0), grid(bx + 3.0)
        # VDD bar from y=6.0 to North VDD rail (strictly clear of South VSS rail at y<=0.0!)
        c.rect("metal4", grid(x_vd - 1.5), 6.0, grid(x_vd + 1.5), grid(y_vdd_n + 2.0))
        # VSS bar from South VSS rail to y=52.2 (strictly 1.3 um clear of North VDD rail at y>=53.5!)
        c.rect("metal4", grid(x_vs - 1.5), grid(y_vss_s - 2.0), grid(x_vs + 1.5), 52.2)
        for by in big_rows:
            for yoff in (-4.5, +1.5, +7.5):
                yc = grid(by + yoff)
                via_array(c, "via3", grid(x_vd - 1.2), grid(yc - 0.50), grid(x_vd + 1.2), grid(yc + 0.50))
            for yoff in (-7.5, -1.5, +4.5):
                yc = grid(by + yoff)
                via_array(c, "via3", grid(x_vs - 1.2), grid(yc - 0.50), grid(x_vs + 1.2), grid(yc + 0.50))
        # Strap South & North substrate taps (y=1.5, 51.5) to VSS M4 bars via M2->via2->M3->via3!
        for yt in (1.5, 51.5):
            c.rect("metal2", grid(x_vs - 1.4), grid(yt - 0.55), grid(x_vs + 1.4), grid(yt + 0.55))
            c.rect("metal3", grid(x_vs - 1.4), grid(yt - 0.55), grid(x_vs + 1.4), grid(yt + 0.55))
            via_array(c, "via2", grid(x_vs - 1.1), grid(yt - 0.35), grid(x_vs + 1.1), grid(yt + 0.35))
            via_array(c, "via3", grid(x_vs - 1.1), grid(yt - 0.35), grid(x_vs + 1.1), grid(yt + 0.35))

    # Connect Left-Bay VDD (R1_0 + trigger N-well tap at y=23.2) -> North VDD M4 rail!
    via1_pad(c, r1_pts[0][0], r1_pts[0][1])
    c.wire("metal2", [r1_pts[0], (r1_pts[0][0], y_vdd_n)], 0.56)
    c.rect("metal2", grid(r1_pts[0][0] - 0.9), grid(y_vdd_n - 1.0), grid(r1_pts[0][0] + 0.9), grid(y_vdd_n + 1.0))
    c.rect("metal3", grid(r1_pts[0][0] - 0.9), grid(y_vdd_n - 1.0), grid(r1_pts[0][0] + 0.9), grid(y_vdd_n + 1.0))
    via_array(c, "via2", grid(r1_pts[0][0] - 0.6), grid(y_vdd_n - 0.7), grid(r1_pts[0][0] + 0.6), grid(y_vdd_n + 0.7))
    via_array(c, "via3", grid(r1_pts[0][0] - 0.6), grid(y_vdd_n - 0.7), grid(r1_pts[0][0] + 0.6), grid(y_vdd_n + 0.7))

    # Trigger VDD tap (y=23.2) -> M3 vertical at x=41.2 -> North VDD M4 rail!
    c.rect("metal2", 20.0, 22.8, 41.8, 23.6)
    c.rect("metal3", 40.4, 22.7, 42.0, grid(y_vdd_n + 1.2))
    via_array(c, "via2", 40.6, 22.9, 41.6, 23.5)
    via_array(c, "via3", 40.6, grid(y_vdd_n - 1.0), 41.8, grid(y_vdd_n + 1.0))

    # Connect Left-Bay VSS (R_rc body rb_pt + C_rc S/D + C_rc sub tap + trigger VSS y=4.5) -> South VSS M4 rail!
    c.wire("metal2", [rb_pt, (rb_pt[0], y_vss_s)], 0.60)
    c.rect("metal2", grid(rb_pt[0] - 0.9), grid(y_vss_s - 1.0), grid(rb_pt[0] + 0.9), grid(y_vss_s + 1.0))
    c.rect("metal3", grid(rb_pt[0] - 0.9), grid(y_vss_s - 1.0), grid(rb_pt[0] + 0.9), grid(y_vss_s + 1.0))
    via_array(c, "via2", grid(rb_pt[0] - 0.6), grid(y_vss_s - 0.7), grid(rb_pt[0] + 0.6), grid(y_vss_s + 0.7))
    via_array(c, "via3", grid(rb_pt[0] - 0.6), grid(y_vss_s - 0.7), grid(rb_pt[0] + 0.6), grid(y_vss_s + 0.7))

    # C_rc VSS right edge -> M3 vertical down to South VSS M4 rail!
    x_cap_vss = grid(cx_cap + ic["all_sd_xs"][-1])
    c.wire("metal2", [(x_cap_vss, cy_c1), (x_cap_vss, cy_c2)], 0.80)
    c.rect("metal3", grid(x_cap_vss - 0.8), grid(y_vss_s - 1.0), grid(x_cap_vss + 0.8), grid(cy_c2 + 1.0))
    for vy in (cy_c1, 37.80, cy_c2):
        c.rect("metal2", grid(x_cap_vss - 0.7), grid(vy - 0.6), grid(x_cap_vss + 0.7), grid(vy + 0.6))
        via_array(c, "via2", grid(x_cap_vss - 0.5), grid(vy - 0.4), grid(x_cap_vss + 0.5), grid(vy + 0.4))
    via_array(c, "via3", grid(x_cap_vss - 0.6), grid(y_vss_s - 0.7), grid(x_cap_vss + 0.6), grid(y_vss_s + 0.7))
    # Trigger VSS tap (y=4.5) -> South VSS rail on M2/M3
    c.rect("metal2", 20.0, 4.0, 41.5, 5.0)
    via_array(c, "via2", grid(x_cap_vss - 0.5), 4.2, grid(x_cap_vss + 0.5), 4.8)

    # 100% Perimeter Ports on M4 (North VDD, South VSS), ZERO metal5!
    c.port("vdd", "metal4", 50.0, grid(y_vdd_n + 1.5))
    c.port("vss", "metal4", 50.0, grid(y_vss_s - 1.5))

    mag_path = work_dir / f"{cname}.mag"
    c.write(mag_path)

    # Exact flat 1:1 Netgen LVS reference (matches `hs_esd_clamp_1v8.spice` verbatim!)
    ref_path = work_dir / f"{cname}_ref.spice"
    ref_path.write_text(f"""* Exact LVS reference for {cname} (1:1 with analog/io/hs_5g/spice/hs_esd_clamp_1v8.spice)
.subckt {cname} vdd vss
Xr1 vdd  rc_a vss sky130_fd_pr__res_high_po_0p35 l=48.0
Xr2 rc_a rc_b vss sky130_fd_pr__res_high_po_0p35 l=48.0
Xr3 rc_b rc_c vss sky130_fd_pr__res_high_po_0p35 l=48.0
Xr4 rc_c rc_mid vss sky130_fd_pr__res_high_po_0p35 l=48.0
Xcm1 rc_mid vss sky130_fd_pr__cap_mim_m3_1 w=20.0 l=20.0
Xcm2 rc_mid vss sky130_fd_pr__cap_mim_m3_1 w=20.0 l=20.0
Xc1 vss rc_mid vss vss sky130_fd_pr__nfet_01v8 w=10.0 l=4.0 m=8
Xp1 n1 rc_mid vdd vdd sky130_fd_pr__pfet_01v8 w=2.0 l=0.50 m=1
Xn1 n1 rc_mid vss vss sky130_fd_pr__nfet_01v8 w=2.0 l=0.18 m=1
Xp2 n2 n1 vdd vdd sky130_fd_pr__pfet_01v8 w=2.0 l=0.18 m=4
Xn2 n2 n1 vss vss sky130_fd_pr__nfet_01v8 w=4.0 l=0.18 m=4
Xp3 gate_big n2 vdd vdd sky130_fd_pr__pfet_01v8 w=4.0 l=0.18 m=16
Xn3 gate_big n2 vss vss sky130_fd_pr__nfet_01v8 w=4.0 l=0.18 m=6
Xbig vdd gate_big vss vss sky130_fd_pr__nfet_01v8 w=20.0 l=0.18 m=90
.ends {cname}
""")
    return mag_path, ref_path, {"w_bigfet_tot_um": 1800.0, "l_bigfet_um": 0.18, "n_fingers_bigfet": 90, "c_mim_timer_pf": 1.63}


# ---------------------------------------------------------------------------
# CELL 4: `serdes_5g_hs_io_cell_pdk` (Assembled GSSG-Ready Single-Pin 5G HS I/O)
# ---------------------------------------------------------------------------
def build_hs_io_cell_pdk(
    cache: PdkCache,
    tcoil_cfg: dict[str, Any],
    cb_w_um: float,
    work_dir: Path,
) -> tuple[Path, Path, Path, dict[str, Any]]:
    """Assemble modular single-pin 5G HS I/O cell:
      West   [x=0..60]   : 60x60 um Octagonal M5+glass bondpad + fillblock
      Center [x=64..128] : Stacked M5/M4 Bridged T-Coil + North MIM Cb bridge cap
      East   [x=132..166]: 4x(1x50 um) 11v0 Dual-Diode ESD (connected to T-coil M3 TAP!)
      GSSG-ready height ~78 um: VDD/VSS M4 vertical buses run South-to-North for seamless abutment!
    """
    cname = "serdes_5g_hs_io_cell_pdk"
    c = Cell()

    # 1. West: 60x60 um Octagonal M5 + 54x54 um glass bondpad centered at (30.0, 0.0)
    cx_pad, cy_pad = 30.0, 0.0
    c.rect("fillblock", -2.0, -32.0, 62.0, +32.0)
    polys = [
        ("metal5", oct_pts(60.0, cx_pad, cy_pad)),
        ("glass",  oct_pts(54.0, cx_pad, cy_pad)),
    ]

    # 2. Center: Stacked M5/M4 T-Coil centered at (96.0, -4.0) (sits cleanly inside y in [-35..+41]!)
    cx_tc, cy_tc = 96.0, -4.0
    tc = add_tcoil_m5m4_structure(c, cache, tcoil_cfg, cx=cx_tc, cy=cy_tc, cb_w_um=cb_w_um, include_guard=False)

    # Connect Octagonal Pad East edge (x=60, y=-4) -> straight wide 6 um M5 into T-coil West `pad` (x=67)!
    c.rect("metal5", 58.0, grid(cy_tc - 3.0), grid(tc["pad_xy"][0] + 1.0), grid(cy_tc + 3.0))

    # 3. East: 4x(1x50 um) 11v0 Dual-Diode ESD array centered at (142.0, 4.0) & (158.0, 4.0)
    y_rail_s, y_rail_n = -33.0, +41.0
    esd = add_esd_dual_diode_array(
        c, cache,
        cx_dn=142.0, cx_dp=158.0, cy=4.0,
        y_vss_s=-28.0, y_vss_n=+36.0,
        x_vdd_e=167.5, y_tap_bus=-12.0,
    )
    # Extend VSS & VDD M4 rails all the way to North (+41.0) & South (-33.0) perimeter for GSSG abutment!
    c.rect("metal4", grid(esd["vss_x_w"] - 1.5), y_rail_s, grid(esd["vss_x_w"] + 1.5), y_rail_n)
    c.rect("metal4", grid(esd["vdd_x_e"] - 2.0), y_rail_s, grid(esd["vdd_x_e"] + 2.0), y_rail_n)

    # 4. Connect T-Coil South M3 TAP (`cx_tc=96, y=-33`) -> wide 6 um M3 bus East to x=129.0 (strictly
    #    West of dn4 VSS bar at x=134.4!), turn North to y=-12.0, then pass East UNDER M4 VSS straight into ESD TAP!
    tx, ty = tc["tap_xy"]
    x_tap_turn = 129.0
    c.rect("metal3", grid(tx - 3.0), grid(ty - 3.0), grid(x_tap_turn + 3.0), grid(ty + 3.0))
    c.rect("metal3", grid(x_tap_turn - 3.0), grid(ty - 3.0), grid(x_tap_turn + 3.0), grid(esd["tap_y"] + 3.0))
    c.rect("metal3", grid(x_tap_turn - 3.0), grid(esd["tap_y"] - 3.0), grid(esd["tap_x_lo"] + 1.0), grid(esd["tap_y"] + 3.0))

    # 5. Route T-Coil East M4 `core` (`x=125, y=-4`) cleanly to East perimeter (`x=172.0`) WITHOUT touching
    #    vertical M4 VSS (x=134.4) or VDD (x=167.5)!
    #    Drop `core` cleanly to M3? Wait: ESD M3 straps are at y=-12, +4, +20 -> y=-4 is 100% OPEN on M3 (`-9..-1` is clear, wait: tap_y=-12 has [-15..-9], cy=4 has [+2..+6] -> gap `-9..+2` = 11 um WIDE OPEN!!)!
    #    Wait: check `x_mid_gap = 150.0` M3 vertical strap between dn4 & dp4 (`y in [-15..+22]`).
    #    Instead, route `core` cleanly on **`metal5`**? Better: keep `core` on `metal4` along the clear North-East
    #    corridor OR bridge over M4 VDD/VSS using short `metal5` jumper (`4 um` wide, `< 8 um` long!) at `y = -4`!
    #    WAIT A SECOND! A clean short `metal5` bridge at `y = -4` (over M4 VSS and M4 VDD) keeps `core` straight as
    #    an arrow at `y = -4`, drops back to `metal4` at `x = 171.5` East perimeter! Zero M3 clash, zero detour!
    kx, ky = tc["core_xy"]
    c.rect("metal4", grid(kx - 1.0), grid(ky - 1.5), 130.5, grid(ky + 1.5))
    c.rect("metal5", 127.0, grid(ky - 1.6), 174.0, grid(ky + 1.6))
    c.rect("metal4", 170.5, grid(ky - 1.5), 175.0, grid(ky + 1.5))
    via4_pad(c, 128.8, ky)
    via4_pad(c, 172.2, ky)

    # 6. 100% Perimeter Ports: `pad` (West M5), `core` (East M4), `vss` (South/North M4), `vdd` (South/North M4)
    c.port("pad",  "metal5", 1.5, 0.0)
    c.port("core", "metal4", 174.5, ky)
    c.port("vss",  "metal4", esd["vss_x_w"], grid(y_rail_s + 0.5))
    c.port("vdd",  "metal4", esd["vdd_x_e"], grid(y_rail_s + 0.5))

    mag_path = work_dir / f"{cname}.mag"
    write_mag_with_polygons(c, polys, mag_path, work_dir)

    # Diagnostic open-tap LVS cell (erases ONLY the center via4/via3 pillar of the T-coil)
    # so Netgen independently verifies ALL 8 ESD diodes on `tap` + MIM `Cb` across `pad <-> core` + `vdd/vss`!
    c_diag = Cell()
    c_diag.rects = {k: list(v) for k, v in c.rects.items()}
    c_diag.labels = list(c.labels)
    c_diag.port("tap", "metal3", tx, ty)
    open_mag = work_dir / f"{cname}_lvs_open.mag"
    write_mag_with_polygons(
        c_diag, polys, open_mag, work_dir,
        erase_boxes=[
            ("via4", cx_tc - 3.2, cy_tc - 3.2, cx_tc + 3.2, cy_tc + 3.2),
            ("via3", cx_tc - 3.2, cy_tc - 3.2, cx_tc + 3.2, cy_tc + 3.2),
        ],
    )
    open_ref = work_dir / f"{cname}_lvs_open_ref.spice"
    ref_lines = [
        f"* Exact open-coil LVS reference for {cname} (verifies Cb MIM + 4x N-diode + 4x P-diode + VDD/VSS)",
        f".subckt {cname}_lvs_open pad core vdd vss tap",
        f"Xcb pad core sky130_fd_pr__cap_mim_m3_1 l={grid(cb_w_um):.3f} w={grid(cb_w_um):.3f}",
    ]
    for i in range(4):
        ref_lines.append(f"Xdn{i} vss tap sky130_fd_pr__diode_pw2nd_11v0 perim=1.02e+08 area=5e+13")
        ref_lines.append(f"Xdp{i} tap vdd sky130_fd_pr__diode_pd2nw_11v0 perim=1.02e+08 area=5e+13")
    ref_lines += [f".ends {cname}_lvs_open", ""]
    open_ref.write_text("\n".join(ref_lines))

    return mag_path, open_mag, open_ref, {"tcoil": tc, "esd": esd}


# ---------------------------------------------------------------------------
# Verification & White-Background PNG Renderer (supports both `rect` & `tri`!)
# ---------------------------------------------------------------------------
def run_magic_drc_extract(mag_path: Path, work_dir: Path) -> dict[str, Any]:
    cname = mag_path.stem
    tcl = work_dir / f"_verify_{cname}.tcl"
    tcl.write_text("\n".join([
        "drc off",
        f"load {cname}",
        "select top cell",
        "drc on",
        "drc euclidean on",
        "drc style drc(full)",
        "drc check",
        "drc catchup",
        'puts "DRC_TOTAL [drc list count total]"',
        'foreach {why boxes} [drc listall why] { puts "DRC_RULE [llength $boxes] | $why" }',
        "drc off",
        "extract all",
        "ext2spice lvs",
        f"ext2spice -o {cname}_lvs.spice",
        "ext2spice cthresh 0",
        "ext2spice extresist off",
        f"ext2spice -o {cname}_pex.spice",
        "quit -noprompt",
    ]) + "\n")
    res = mu.run_magic(tcl, work_dir, timeout=180)
    (work_dir / f"{cname}_magic.log").write_text(res.log)
    m_drc = re.search(r"DRC_TOTAL (\d+)", res.log)
    drc_total = int(m_drc.group(1)) if m_drc else -1
    drc_rules = [f"{m.group(1)} | {m.group(2).strip()}" for m in re.finditer(r"DRC_RULE (\d+) \| (.+)", res.log)]

    # Parse bbox, metal5 area share, and CPEX lumped capacitances
    bbox, m5_area, tot_area = _parse_mag_stats(mag_path)
    caps_ff = _parse_pex_caps(work_dir / f"{cname}_pex.spice")
    ports = exported_ports(work_dir / f"{cname}_lvs.spice", cname)
    return {
        "drc_total": drc_total,
        "drc_rules": drc_rules,
        "bbox_um": [round(v, 3) for v in bbox],
        "width_um": round(bbox[2] - bbox[0], 3),
        "height_um": round(bbox[3] - bbox[1], 3),
        "area_um2": round((bbox[2] - bbox[0]) * (bbox[3] - bbox[1]), 2),
        "m5_pct": round(100.0 * m5_area / max(tot_area, 1.0), 2),
        "exported_ports": ports,
        "pex_caps_ff": caps_ff,
        "lvs_spice": str(work_dir / f"{cname}_lvs.spice"),
    }


def run_netgen_lvs(lvs_spice: Path, top: str, ref_spice: Path, work_dir: Path) -> dict[str, Any]:
    out_log = work_dir / f"{top}_netgen.log"
    res = mu.netgen(lvs_spice, top, ref_spice, out_log, work_dir)
    txt = res.stdout + "\n" + (out_log.read_text() if out_log.exists() else "")
    matched = "Circuits match uniquely" in res.stdout
    prop_err = "Property errors were found" in res.stdout
    disc = sorted(set(re.findall(r"disconnected node:\s*(\S+)", txt, re.I)))
    ports = exported_ports(lvs_spice, top)
    ok = matched and (not prop_err) and (not disc) and bool(ports)
    return {
        "lvs_ok": ok,
        "circuits_match_uniquely": matched,
        "prop_err": prop_err,
        "disconnected": disc,
        "exported_ports": ports,
        "log": str(out_log),
    }


def _parse_pex_caps(pex_path: Path) -> dict[str, float]:
    if not pex_path.exists():
        return {}
    caps: dict[str, float] = {}
    for ln in pex_path.read_text().splitlines():
        if not ln.startswith("C"):
            continue
        toks = ln.split()
        if len(toks) < 4:
            continue
        s = toks[3].lower()
        val = float(s[:-1]) if s.endswith("f") else (float(s[:-1]) * 1e3 if s.endswith("p") else float(s) * 1e15)
        k = "--".join(sorted((toks[1], toks[2])))
        caps[k] = round(caps.get(k, 0.0) + val, 3)
    return caps


def _parse_mag_shapes(mag_path: Path):
    """Parse both `rect` and 45-degree `tri` shapes + labels from a Magic .mag file."""
    U = 200.0
    layer = None
    rects = []
    tris = []
    labels = []
    for ln in mag_path.read_text().splitlines():
        m = re.match(r"^<< (\S+) >>$", ln)
        if m:
            layer = m.group(1).replace("metal", "m")
            continue
        if layer is None or layer in ("checkpaint", "labels", "properties", "end"):
            if ln.startswith(("rlabel ", "flabel ")):
                ml = re.match(r"^[rf]label \S+ (?:s )?(-?\d+) (-?\d+) (-?\d+) (-?\d+) \d+ (?:.* )?(\S+)$", ln)
                if ml:
                    labels.append((ml.group(5), (int(ml.group(1)) + int(ml.group(3))) / (2 * U),
                                   (int(ml.group(2)) + int(ml.group(4))) / (2 * U)))
            continue
        mr = re.match(r"^rect (-?\d+) (-?\d+) (-?\d+) (-?\d+)$", ln)
        if mr:
            x1, y1, x2, y2 = (int(v) / U for v in mr.groups())
            rects.append((layer, x1, y1, x2, y2))
            continue
        mt = re.match(r"^tri (-?\d+) (-?\d+) (-?\d+) (-?\d+) (\S+)$", ln)
        if mt:
            x1, y1, x2, y2 = (int(v) / U for v in mt.groups()[:4])
            ori = mt.group(5)
            # Magic tri corner encoding (sw/se/nw/ne = which corner of bbox is the right angle)
            if ori == "sw":
                pts = [(x1, y1), (x2, y1), (x1, y2)]
            elif ori == "se":
                pts = [(x1, y1), (x2, y1), (x2, y2)]
            elif ori == "nw":
                pts = [(x1, y1), (x2, y2), (x1, y2)]
            else:  # ne
                pts = [(x2, y1), (x2, y2), (x1, y2)]
            tris.append((layer, pts))
    return rects, tris, labels


def _parse_mag_stats(mag_path: Path) -> tuple[tuple[float, float, float, float], float, float]:
    rects, tris, _ = _parse_mag_shapes(mag_path)
    xs, ys = [], []
    m5_area = 0.0
    for lyr, x1, y1, x2, y2 in rects:
        if lyr == "fillblock":
            continue
        xs.extend([x1, x2]); ys.extend([y1, y2])
        if lyr == "m5":
            m5_area += (x2 - x1) * (y2 - y1)
    for lyr, pts in tris:
        if lyr == "fillblock":
            continue
        xs.extend([p[0] for p in pts]); ys.extend([p[1] for p in pts])
        if lyr == "m5":
            # triangle area = 0.5 * |det|
            (ax, ay), (bx, by), (cx, cy) = pts
            m5_area += 0.5 * abs((bx - ax) * (cy - ay) - (cx - ax) * (by - ay))
    bb = (min(xs), min(ys), max(xs), max(ys))
    return bb, m5_area, (bb[2] - bb[0]) * (bb[3] - bb[1])


LAYER_COLORS = {
    "fillblock": "#e5e7eb",
    "nwell": "#f5e6a8",
    "psubdiff": "#8ecf8e", "mvpsubdiff": "#8ecf8e",
    "pdiff": "#f4a582", "mvpdiff": "#f4a582",
    "nsubdiff": "#a6cee3", "mvnsubdiff": "#a6cee3",
    "ndiff": "#7fb3e8", "mvndiff": "#7fb3e8",
    "mvndiode": "#3b82f6", "mvpdiode": "#ec4899",
    "mvndiodec": "#1e3a8a", "mvpdiodec": "#9d174d",
    "psubdiffcont": "#2e7d32", "mvpsubdiffcont": "#2e7d32",
    "nsubdiffcont": "#2e7d32", "mvnsubdiffcont": "#2e7d32",
    "ndiffc": "#212121", "pdiffc": "#212121",
    "xpolyres": "#e879f9", "xpolycontact": "#9333ea",
    "poly": "#d95f02", "nmos": "#d95f02", "pmos": "#e11d48", "polycont": "#a04000",
    "locali": "#b39ddb", "viali": "#7e57c2",
    "m1": "#5c6bc0", "via1": "#00a000",
    "m2": "#26a69a", "via2": "#212121",
    "m3": "#ef5350", "mimcap": "#ffd54f", "mimcapcontact": "#ffb300", "via3": "#212121",
    "m4": "#42a5f5", "via4": "#111827",
    "m5": "#8d6e63", "glass": "#fde047",
}
LAYER_Z = {k: i for i, k in enumerate(LAYER_COLORS)}


def render_mag_png(mag_path: Path, out_png: Path, title: str, subtitle: str = "") -> None:
    """Render clean white-background publication-grade Magic `.mag` PNG (supports 45-deg octagons)."""
    rects, tris, labels = _parse_mag_shapes(mag_path)
    fig, ax = plt.subplots(figsize=(14, 9), facecolor="white")
    ax.set_facecolor("white")

    present = set()
    for lyr, x1, y1, x2, y2 in rects:
        if lyr not in LAYER_COLORS:
            continue
        present.add(lyr)
        is_special = lyr in ("mimcap", "glass", "fillblock")
        alpha = 0.25 if lyr == "fillblock" else (0.45 if lyr in ("mimcap", "glass") else (0.72 if lyr in ("m1", "m2", "m3", "m4", "m5") else 0.88))
        ec = "#ca8a04" if lyr == "glass" else ("#d97706" if lyr == "mimcap" else ("#9ca3af" if lyr == "fillblock" else "none"))
        ax.add_patch(Rectangle((x1, y1), x2 - x1, y2 - y1, facecolor=LAYER_COLORS[lyr],
                               edgecolor=ec, linewidth=0.9 if is_special else 0.0,
                               hatch="//" if lyr in ("mimcap", "glass") else None,
                               alpha=alpha, zorder=LAYER_Z[lyr]))
    for lyr, pts in tris:
        if lyr not in LAYER_COLORS:
            continue
        present.add(lyr)
        alpha = 0.45 if lyr == "glass" else 0.72
        ax.add_patch(MplPolygon(pts, closed=True, facecolor=LAYER_COLORS[lyr],
                                edgecolor="none", alpha=alpha, zorder=LAYER_Z[lyr]))

    for name, x, y in labels:
        ax.plot([x], [y], marker="o", ms=5, color="#111827", markerfacecolor="#fef08a", zorder=200)
        ax.text(x + 0.8, y + 0.8, name, fontsize=9, fontweight="bold", color="#111827",
                bbox=dict(boxstyle="round,pad=0.18", facecolor="white", edgecolor="#111827", alpha=0.88), zorder=201)

    xs = [r[1] for r in rects] + [r[3] for r in rects] + [p[0] for _, pts in tris for p in pts]
    ys = [r[2] for r in rects] + [r[4] for r in rects] + [p[1] for _, pts in tris for p in pts]
    pad_m = max(4.0, 0.05 * max(max(xs) - min(xs), max(ys) - min(ys)))
    ax.set_xlim(min(xs) - pad_m, max(xs) + pad_m)
    ax.set_ylim(min(ys) - pad_m, max(ys) + pad_m)
    ax.set_aspect("equal")
    ax.set_xlabel("x (µm)", fontsize=10)
    ax.set_ylabel("y (µm)", fontsize=10)
    full_title = f"{title}\n{subtitle}" if subtitle else title
    ax.set_title(full_title, fontsize=11, fontweight="bold")
    ax.grid(True, lw=0.3, alpha=0.45, color="#9ca3af")

    leg_keys = [k for k in LAYER_COLORS if k in present]
    handles = [Rectangle((0, 0), 1, 1, facecolor=LAYER_COLORS[k], alpha=0.8) for k in leg_keys]
    ax.legend(handles, leg_keys, fontsize=7.5, loc="upper left", bbox_to_anchor=(1.01, 1.0), frameon=True)
    fig.tight_layout()
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, dpi=150, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    print(f"  [PNG] wrote {out_png}", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--install", action="store_true", help="Copy signed-off .mag/.spice/summary to variants/hs_io_5g_pdk")
    args = ap.parse_args()

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    cache = PdkCache(RESULTS_DIR / "_pdk_cache")

    # Load openEMS winner geometry & optimal MIM bridge cap C_b
    em_data = json.loads(EM_SUMMARY.read_text())
    winner = em_data["winner"]
    tcoil_cfg = em_data["scenarios"][winner]["config"]
    cb_opt_ff = float(em_data["scenarios"][winner]["optimal_Cb_mim_ff"])
    # Solve 2.0*w^2 + 0.76*w = cb_opt_ff (min w=2.0 um per SKY130A cap_mim_m3_1 DRC!)
    w_cb = max(2.0, grid((-0.76 + math.sqrt(0.76**2 + 8.0 * max(cb_opt_ff, 12.0))) / 4.0))
    print(f"=== Building SKY130A HS I/O PDK Cells (EM winner={winner}, Cb_opt={cb_opt_ff:.1f} fF -> MIM w=l={w_cb:.3f} um) ===", flush=True)

    summary_cells: dict[str, Any] = {}

    # 1. Pad + 2 kV HBM Dual-Diode ESD
    print("[1/4] Building serdes_5g_hs_pad_esd_pdk ...", flush=True)
    m1, r1, info1 = build_hs_pad_esd_pdk(cache, RESULTS_DIR)
    v1 = run_magic_drc_extract(m1, RESULTS_DIR)
    lvs1 = run_netgen_lvs(Path(v1["lvs_spice"]), m1.stem, r1, RESULTS_DIR)
    png1 = PREVIEW_DIR / "hs_io_5g_pad_esd_pdk.png"
    render_mag_png(m1, png1, f"serdes_5g_hs_pad_esd_pdk ({v1['width_um']:.1f} × {v1['height_um']:.1f} µm)",
                   f"60×60 µm Oct M5/Glass Pad + 4×(1×50 µm) 11V0 Dual-Diode ESD | DRC={v1['drc_total']} | LVS={'MATCH' if lvs1['lvs_ok'] else 'FAIL'}")
    summary_cells[m1.stem] = {**v1, "lvs": lvs1, "meta": info1, "png": str(png1.relative_to(REPO)), "mag_sha256": sha256_file(m1)}
    print(f"  => {m1.stem}: {v1['width_um']}x{v1['height_um']} um | DRC={v1['drc_total']} | LVS={lvs1['lvs_ok']} | ports={v1['exported_ports']}", flush=True)

    # 2. Stacked M5/M4 Bridged T-Coil + MIM Cb
    print("[2/4] Building serdes_5g_tcoil_m5m4_pdk ...", flush=True)
    m2, m2_open, r2_open, info2 = build_tcoil_pdk(cache, tcoil_cfg, w_cb, RESULTS_DIR)
    v2 = run_magic_drc_extract(m2, RESULTS_DIR)
    v2_open = run_magic_drc_extract(m2_open, RESULTS_DIR)
    lvs2_open = run_netgen_lvs(Path(v2_open["lvs_spice"]), m2_open.stem, r2_open, RESULTS_DIR)
    png2 = PREVIEW_DIR / "hs_io_5g_tcoil_m5m4_pdk.png"
    render_mag_png(m2, png2, f"serdes_5g_tcoil_m5m4_pdk ({v2['width_um']:.1f} × {v2['height_um']:.1f} µm)",
                   f"openEMS-Matched {tcoil_cfg['d5_um']:.0f}µm M5/{tcoil_cfg['d4_um']:.0f}µm (M4||M3) T-Coil + {w_cb:.2f}µm MIM Cb | DRC={v2['drc_total']} | Open-Tap Cb LVS={'MATCH' if lvs2_open['lvs_ok'] else 'FAIL'}")
    summary_cells[m2.stem] = {
        **v2, "open_tap_cpex_caps_ff": v2_open["pex_caps_ff"], "open_tap_lvs": lvs2_open,
        "meta": info2, "png": str(png2.relative_to(REPO)), "mag_sha256": sha256_file(m2),
    }
    print(f"  => {m2.stem}: {v2['width_um']}x{v2['height_um']} um | DRC={v2['drc_total']} | Open-Tap Cb LVS={lvs2_open['lvs_ok']} | ports={v2['exported_ports']}", flush=True)

    # 3. Local 1.8 V Active RC BigFET Clamp (M5 = 0%!)
    print("[3/4] Building serdes_5g_esd_clamp_1v8_pdk ...", flush=True)
    m3, r3, info3 = build_esd_clamp_pdk(cache, RESULTS_DIR)
    v3 = run_magic_drc_extract(m3, RESULTS_DIR)
    lvs3 = run_netgen_lvs(Path(v3["lvs_spice"]), m3.stem, r3, RESULTS_DIR)
    png3 = PREVIEW_DIR / "hs_io_5g_esd_clamp_1v8_pdk.png"
    render_mag_png(m3, png3, f"serdes_5g_esd_clamp_1v8_pdk ({v3['width_um']:.1f} × {v3['height_um']:.1f} µm)",
                   f"1.8 V RC BigFET Rail Clamp (W=1800µm, L=0.18µm) | M5={v3['m5_pct']}% | DRC={v3['drc_total']} | LVS={'MATCH' if lvs3['lvs_ok'] else 'FAIL'}")
    summary_cells[m3.stem] = {**v3, "lvs": lvs3, "meta": info3, "png": str(png3.relative_to(REPO)), "mag_sha256": sha256_file(m3)}
    print(f"  => {m3.stem}: {v3['width_um']}x{v3['height_um']} um | M5={v3['m5_pct']}% | DRC={v3['drc_total']} | LVS={lvs3['lvs_ok']} | ports={v3['exported_ports']}", flush=True)

    # 4. Assembled Single-Pin 5G HS I/O Cell (GSSG-ready!)
    print("[4/4] Building serdes_5g_hs_io_cell_pdk ...", flush=True)
    m4, m4_open, r4_open, info4 = build_hs_io_cell_pdk(cache, tcoil_cfg, w_cb, RESULTS_DIR)
    v4 = run_magic_drc_extract(m4, RESULTS_DIR)
    v4_open = run_magic_drc_extract(m4_open, RESULTS_DIR)
    lvs4_open = run_netgen_lvs(Path(v4_open["lvs_spice"]), m4_open.stem, r4_open, RESULTS_DIR)
    png4 = PREVIEW_DIR / "hs_io_5g_cell_pdk.png"
    render_mag_png(m4, png4, f"serdes_5g_hs_io_cell_pdk ({v4['width_um']:.1f} × {v4['height_um']:.1f} µm, GSSG Pitch ~78 µm)",
                   f"Oct Pad + M5/M4 T-Coil + MIM Cb + 2 kV Dual-Diode ESD | DRC={v4['drc_total']} | Open-Coil LVS={'MATCH' if lvs4_open['lvs_ok'] else 'FAIL'}")
    summary_cells[m4.stem] = {
        **v4, "open_coil_lvs": lvs4_open, "open_coil_cpex_caps_ff": v4_open["pex_caps_ff"],
        "meta": info4, "png": str(png4.relative_to(REPO)), "mag_sha256": sha256_file(m4),
    }
    print(f"  => {m4.stem}: {v4['width_um']}x{v4['height_um']} um | DRC={v4['drc_total']} | Open-Coil LVS={lvs4_open['lvs_ok']} | ports={v4['exported_ports']}", flush=True)

    # Check ALL hard signoff gates!
    all_drc_zero = all(summary_cells[k]["drc_total"] == 0 for k in summary_cells)
    all_lvs_ok = (
        summary_cells["serdes_5g_hs_pad_esd_pdk"]["lvs"]["lvs_ok"]
        and summary_cells["serdes_5g_tcoil_m5m4_pdk"]["open_tap_lvs"]["lvs_ok"]
        and summary_cells["serdes_5g_esd_clamp_1v8_pdk"]["lvs"]["lvs_ok"]
        and summary_cells["serdes_5g_hs_io_cell_pdk"]["open_coil_lvs"]["lvs_ok"]
    )
    clamp_m5_zero = summary_cells["serdes_5g_esd_clamp_1v8_pdk"]["m5_pct"] == 0.0

    layout_summary = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "em_winner": winner,
        "cb_mim_w_um": w_cb,
        "all_drc_zero": all_drc_zero,
        "all_lvs_ok": all_lvs_ok,
        "clamp_m5_zero": clamp_m5_zero,
        "cells": summary_cells,
    }
    (RESULTS_DIR / "layout_summary.json").write_text(json.dumps(layout_summary, indent=2) + "\n")
    print(f"=== LAYOUT SIGNOFF: all_drc_zero={all_drc_zero}, all_lvs_ok={all_lvs_ok}, clamp_m5_zero={clamp_m5_zero} ===", flush=True)

    if args.install and all_drc_zero and all_lvs_ok and clamp_m5_zero:
        VARIANT_DIR.mkdir(parents=True, exist_ok=True)
        for mpath in (m1, m2, m3, m4):
            shutil.copy2(mpath, VARIANT_DIR / mpath.name)
            shutil.copy2(RESULTS_DIR / f"{mpath.stem}_lvs.spice", VARIANT_DIR / f"{mpath.stem}_lvs.spice")
        for rpath in (r1, r2_open, r3, r4_open):
            shutil.copy2(rpath, VARIANT_DIR / rpath.name)
        (VARIANT_DIR / "summary.json").write_text(json.dumps(layout_summary, indent=2) + "\n")
        print(f"Installed all 4 signed-off PDK cells -> {VARIANT_DIR}", flush=True)
    elif not (all_drc_zero and all_lvs_ok and clamp_m5_zero):
        for k, v in summary_cells.items():
            if v["drc_total"] != 0:
                print(f"  [DRC FAIL] {k}: {v['drc_rules']}", flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
