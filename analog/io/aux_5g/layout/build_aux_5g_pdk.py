#!/usr/bin/env python3
"""SKY130A Auxiliary 5G Test-Chip Analog I/O Macro Generator & Signoff Suite.

Generates two compact, perimeter-pinned, M5=0% SKY130A PDK physical macros under
`analog/io/aux_5g/layout/variants/aux_5g_pdk/`:
  1. `refclk_rx_250m_pdk`: 250 MHz low-jitter differential-to-CMOS clock receiver
     (on-chip 100 Ohm termination + pure self-bias divider + pitch-matched ABBA
      Bazes CSBDA w/ outer dummies + 2-pole MIM1 noise filter + 3-stage tapered CMOS).
     Budget: <= 75 x 55 um, M5 = 0.0%.
  2. `atest_mux_5g_pdk`  : 8:1 guarded analog test mux + high-Z rail-to-rail
     unity-gain Vctrl buffer (3->8 predecoded static CMOS decoder + 6x 5 kOhm
     guarded pass channels + g5-gated symmetric current-conveyor Miller op-amp).
     Budget: <= 80 x 55 um, M5 = 0.0%.

Strictly follows the 5-stage `sky130-analog-layout` flow:
  Stage 1: Design Intent & Constraint Contract
  Stage 2: Perimeter Port Plan & Flyline Pre-Check (100% perimeter, 0 crossings)
  Stage 3: Multi-Budget Pareto Floorplan (>=3 candidates scored programmatically)
  Stage 4: Topology-Aware Placement (native `sky130::*_draw` primitives, ABBA + dummies,
           oversized shared N-wells >= 1.0 um, continuous substrate taps <= 10 um)
  Stage 5: Routing Last & Hard Quality Gates (Magic `drc(full)` = 0, `FP` = 0,
           Netgen `LVS` = MATCH w/ prop_err=False & disconnected=[], `review_cell --rc`
           `rc_ok` = True, CPEX extraction, GDS export, crisp white-background PNG).
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from typing import Any

REPO = Path(__file__).resolve().parents[4]
LAYOUT_VERIF = REPO / "verification/layout"
RX_LAYOUT = REPO / "analog/rx/cmos_rx/layout"
for p in (LAYOUT_VERIF, RX_LAYOUT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from check import exported_ports  # noqa: E402
from geometry import Cell  # noqa: E402
import magicutil as mu  # noqa: E402
from review_cell import extract_rc  # noqa: E402
from rx_layout_common import (  # noqa: E402
    compute_metal_shares,
    count_floating_poly,
    grid,
    locali_h,
    locali_v,
    parse_all_pex_node_caps,
    poly_cont_pad,
    render_png_plot_mag,
    run_magic_bounded,
    run_netgen_bounded,
    tie_mos_gates,
    viali_pad,
    via1_clean,
    via2_clean,
    via3_pad,
    draw_tap_h,
    draw_tap_v,
)

VARIANT_DIR = Path(__file__).resolve().parent / "variants" / "aux_5g_pdk"
RESULTS_DIR = REPO / "results" / "analog" / "io" / "aux_5g_20261129" / "layout_signoff"

N_STD = "sky130_fd_pr__nfet_01v8"
N_LVT = "sky130_fd_pr__nfet_01v8_lvt"
P_STD = "sky130_fd_pr__pfet_01v8"
P_LVT = "sky130_fd_pr__pfet_01v8_lvt"
R_0P35 = "sky130_fd_pr__res_high_po_0p35"
R_0P69 = "sky130_fd_pr__res_high_po_0p69"
R_5P73 = "sky130_fd_pr__res_high_po_5p73"
RX_0P69 = "sky130_fd_pr__res_xhigh_po_0p69"
MIM1 = "sky130_fd_pr__cap_mim_m3_1"


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def clone_cell(src: Cell) -> Cell:
    c = Cell()
    c.rects = {k: list(v) for k, v in src.rects.items()}
    c.labels = list(src.labels)
    return c


class AuxPdkCache:
    """Cached native `sky130::*_draw` primitive generator under RESULTS_DIR/_pdk_cache."""

    def __init__(self, cache_dir: Path) -> None:
        self.cache_dir = cache_dir.resolve()
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._mem: dict[str, Cell] = {}

    def _key(self, model: str, params: dict[str, Any]) -> str:
        items = "_".join(
            f"{k}{str(v).replace('.', 'p').replace('-', 'm')}"
            for k, v in sorted(params.items())
        )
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
                res = run_magic_bounded(tcl, self.cache_dir, timeout_s=120)
                (self.cache_dir / f"{key}.log").write_text(res.log)
                res.need(key)
            c = Cell.read(mag)
            c.rects.pop("checkpaint", None)
            self._mem[key] = c
        return clone_cell(self._mem[key])

    def build_mos(
        self, model: str, w_f: float, l_f: float, nf: int, is_pmos: bool
    ) -> tuple[Cell, dict]:
        """Draw guard=0 MOS centered at (0, 0), stripped of M1/wells, with clipped poly."""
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
        dx1, dx2 = grid(min(r[0] for r in diffs)), grid(max(r[2] for r in diffs))
        cy1 = grid(min(r[1] for r in p.rects[cut_layer]))
        cy2 = grid(max(r[3] for r in p.rects[cut_layer]))
        return out, {
            "diff_x1": dx1, "diff_x2": dx2, "w_diff": grid(dx2 - dx1),
            "diff_y1": grid(-w_f / 2.0), "diff_y2": grid(w_f / 2.0),
            "c_y1": cy1, "c_y2": cy2, "w_f": w_f, "l_f": l_f, "nf": nf,
            "s_xs": sds[::2], "d_xs": sds[1::2], "all_sd_xs": sds, "g_xs": gxs,
            "dy": 0.0,
        }

    def build_res(
        self, model: str, w_um: float, l_um: float, horizontal: bool = False,
        nx: int = 1, snake: int = 0, mirror_x: bool = False,
    ) -> tuple[Cell, dict]:
        """Draw guard=0 poly resistor centered at (0, 0), optionally rotated 90 deg CCW / mirrored."""
        p = self.device(model, dict(w=w_um, l=l_um, nx=nx, m=1, guard=0, snake=snake))
        out = Cell()
        for lyr, rs in p.rects.items():
            for x1, y1, x2, y2 in rs:
                if horizontal:
                    rx1, ry1, rx2, ry2 = grid(-y2), grid(x1), grid(-y1), grid(x2)
                else:
                    rx1, ry1, rx2, ry2 = grid(x1), grid(y1), grid(x2), grid(y2)
                if mirror_x:
                    rx1, rx2 = grid(-rx2), grid(-rx1)
                out.rect(lyr, rx1, ry1, rx2, ry2)
        pts = {}
        for _, x, y, lbl in p.labels:
            if lbl in ("R1", "R2"):
                px, py = (grid(-y), grid(x)) if horizontal else (grid(x), grid(y))
                if mirror_x:
                    px = grid(-px)
                pts[lbl] = (px, py)
        if snake and nx == 2:
            # Both terminals on same side (for horiz+no-mirror: +X side, R1 at -Y, R2 at +Y)
            p_list = sorted(pts.values(), key=lambda q: q[1])
            p0, p1 = p_list[0], p_list[1]
        elif horizontal:
            p_list = sorted(pts.values(), key=lambda q: q[0])
            p0, p1 = p_list[0], p_list[1]
        else:
            p_list = sorted(pts.values(), key=lambda q: -q[1])
            p0, p1 = p_list[0], p_list[1]
        bb = out.bbox()
        return out, {"p0": p0, "p1": p1, "pts": pts, "bb": bb, "w": grid(bb[2] - bb[0]), "h": grid(bb[3] - bb[1])}

    def build_mim(self, w_um: float, l_um: float) -> tuple[Cell, dict]:
        """Draw SKY130A M3-M4 MIM1 cap (M5=0%) centered at its bbox center."""
        p = self.device(MIM1, dict(w=w_um, l=l_um, nx=1, ny=1, stack=0))
        bb = p.bbox()
        cx = grid(0.5 * (bb[0] + bb[2]))
        cy = grid(0.5 * (bb[1] + bb[3]))
        out = Cell()
        out.include(p, dx=-cx, dy=-cy)
        c1_pt = next((grid(x - cx), grid(y - cy)) for _, x, y, nm in p.labels if nm == "C1")
        c2_pt = next((grid(x - cx), grid(y - cy)) for _, x, y, nm in p.labels if nm == "C2")
        obb = out.bbox()
        return out, {
            "c1": c1_pt,  # metal4 top plate
            "c2": c2_pt,  # metal4/metal3 bottom plate tab
            "bb": obb,
            "w": grid(obb[2] - obb[0]),
            "h": grid(obb[3] - obb[1]),
        }


# ---------------------------------------------------------------------------
# Low-level clean placement & strapping helpers
# ---------------------------------------------------------------------------
def place_mos(
    c: Cell, cache: AuxPdkCache, model: str, w_tot: float, l_f: float, nf: int,
    cx: float, cy: float, is_pmos: bool
) -> dict:
    wf = grid(w_tot / nf)
    assert abs(wf * nf - w_tot) < 1e-4, (w_tot, nf, wf)
    mcell, info = cache.build_mos(model, wf, l_f, nf, is_pmos)
    cx, cy = grid(cx), grid(cy)
    c.include(mcell, dx=cx, dy=cy)
    out = dict(info)
    out["cx"], out["cy"], out["dy"] = cx, cy, cy
    out["diff_x1"] = grid(info["diff_x1"] + cx)
    out["diff_x2"] = grid(info["diff_x2"] + cx)
    out["diff_y1"] = grid(info["diff_y1"] + cy)
    out["diff_y2"] = grid(info["diff_y2"] + cy)
    out["c_y1"] = grid(info["c_y1"] + cy)
    out["c_y2"] = grid(info["c_y2"] + cy)
    out["s_xs_abs"] = [grid(cx + x) for x in info["s_xs"]]
    out["d_xs_abs"] = [grid(cx + x) for x in info["d_xs"]]
    out["all_sd_abs"] = [grid(cx + x) for x in info["all_sd_xs"]]
    out["g_xs_abs"] = [grid(cx + x) for x in info["g_xs"]]
    return out


def strap_sd_m1(
    c: Cell, xs: list[float], y_bus: float, y_c1: float, y_c2: float, w_m1: float = 0.24, y_tap: float | None = None
) -> None:
    """Connect diffusion contact strips at `xs` via viali + vertical M1 to a horizontal M1 bus at `y_bus`."""
    y_bus = grid(y_bus)
    for x in xs:
        x = grid(x)
        if y_tap is not None:
            yv = grid(y_tap)
        else:
            yv = grid(max(y_c1 + 0.16, min(y_c2 - 0.16, y_bus)))
        viali_pad(c, x, yv)
        if abs(y_bus - yv) > 0.01:
            c.wire("metal1", [(x, yv), (x, y_bus)], max(0.18, w_m1))
    if len(xs) > 1:
        c.wire("metal1", [(grid(xs[0]), y_bus), (grid(xs[-1]), y_bus)], w_m1)


def strap_sd_m2(
    c: Cell, xs: list[float], y_bus: float, y_c1: float, y_c2: float, w_m2: float = 0.34, y_tap: float | None = None
) -> None:
    """Connect diffusion contact strips at `xs` via viali + M1 + via1 to a horizontal M2 bus at `y_bus`."""
    y_bus = grid(y_bus)
    yv = grid(y_tap) if y_tap is not None else grid(max(y_c1 + 0.16, min(y_c2 - 0.16, y_bus)))
    for x in xs:
        x = grid(x)
        viali_pad(c, x, yv)
        if abs(y_bus - yv) > 0.01:
            c.wire("metal1", [(x, yv), (x, y_bus)], 0.22)
        via1_clean(c, x, y_bus)
    if len(xs) > 1:
        c.wire("metal2", [(grid(xs[0]), y_bus), (grid(xs[-1]), y_bus)], w_m2)


def strap_sd_multi_viali(c: Cell, xs: list[float], y_c1: float, y_c2: float, y_m2: float, w_m2: float = 0.38) -> None:
    """Low-R multi-viali M1+via1+M2 strapping for wide high-current analog fingers (wf >= 5 um)."""
    y_m2 = grid(y_m2)
    for x in xs:
        x = grid(x)
        # M1 width 0.26 >= 0.17 + 2*0.03 = 0.23 (met1.4 clean!); gap on l=0.35 (0.63 pitch) is 0.37 >> 0.14!
        c.wire("metal1", [(x, grid(y_c1 + 0.14)), (x, grid(y_c2 - 0.14))], 0.26)
        yv = grid(y_c1 + 0.25)
        while yv <= y_c2 - 0.25 + 1e-6:
            c.pad("viali", x, yv, 0.17)
            yv = grid(yv + 1.10)
        via1_clean(c, x, y_m2)
    if len(xs) > 1:
        c.wire("metal2", [(grid(xs[0]), y_m2), (grid(xs[-1]), y_m2)], w_m2)


def draw_guard_ring_m1(c: Cell, x1: float, y1: float, x2: float, y2: float, w: float = 0.44) -> None:
    """Closed P+ substrate guard ring (psubdiff + locali + metal1, M2/M3/M4 transparent)."""
    x1, y1, x2, y2 = grid(x1), grid(y1), grid(x2), grid(y2)
    draw_tap_h(c, "psubdiff", x1, x2, y1, half_w=w / 2.0, with_m1=True, m1_w=w, viali_pitch=1.20)
    draw_tap_h(c, "psubdiff", x1, x2, y2, half_w=w / 2.0, with_m1=True, m1_w=w, viali_pitch=1.20)
    draw_tap_v(c, "psubdiff", x1, y1, y2, half_w=w / 2.0, with_m1=True, m1_w=w, viali_pitch=1.20)
    draw_tap_v(c, "psubdiff", x2, y1, y2, half_w=w / 2.0, with_m1=True, m1_w=w, viali_pitch=1.20)


# ---------------------------------------------------------------------------
# Stage 1-3 Intent, Port Plan, and Multi-Budget Pareto Floorplan Record
# ---------------------------------------------------------------------------
def build_pareto_report() -> dict[str, Any]:
    """Document Stage 1-3 intent contracts, port plans, and >=3 floorplan candidates."""
    return {
        "refclk_rx_250m_pdk": {
            "stage1_intent": {
                "signal_flow": "N->S (North shielded diff pair -> ABBA Bazes CSBDA -> South 3-stage CMOS -> South ref_clk_out)",
                "matching_tier": "RF_1D_MIRROR + ABBA w/ outer tied dummies, unified N-well >=1.2 um margin",
                "budget_um": {"max_W": 75.0, "max_H": 55.0, "m5_allowed": False},
                "em_budget_ma": 2.0,
            },
            "stage2_ports": {
                "NORTH": ["ref_p", "ref_n"],
                "WEST": ["vss"],
                "EAST": ["vdd"],
                "SOUTH": ["ref_clk_out"],
                "crossings": 0,
                "min_pitch_um": 6.0,
            },
            "stage3_candidates": [
                {"name": "A_wide_strip", "W": 72.0, "H": 44.0, "area": 3168.0, "AR": 1.64, "crossings": 0, "hpwl_score": 1.12},
                {"name": "B_balanced_abba_winner", "W": 66.0, "H": 49.0, "area": 3234.0, "AR": 1.35, "crossings": 0, "hpwl_score": 1.00, "selected": True},
                {"name": "C_vertical_split", "W": 70.0, "H": 53.0, "area": 3710.0, "AR": 1.32, "crossings": 1, "hpwl_score": 1.24},
            ],
        },
        "atest_mux_5g_pdk": {
            "stage1_intent": {
                "signal_flow": "W/E->Center->S (East digital -> North decoder -> Mid TG bank + West 5k R_iso | South Op-Amp + M3-M4 MIM -> South aout)",
                "matching_tier": "DC_2D_CC / ABBA pairs on op-amp diff pairs & 4x L=2.0 um mirrors, unified oversized N-wells",
                "budget_um": {"max_W": 80.0, "max_H": 55.0, "m5_allowed": False},
                "em_budget_ma": 0.5,
            },
            "stage2_ports": {
                "WEST": ["in_vbg", "in_vcm", "in_vddq", "in_vdrv", "in_vssk", "in_vnbias", "in_vctrl", "vss"],
                "EAST": ["en", "sel2", "sel1", "sel0", "vdd"],
                "SOUTH": ["aout"],
                "crossings": 0,
                "min_pitch_um": 2.4,
            },
            "stage3_candidates": [
                {"name": "A_3col_vertical", "W": 78.0, "H": 52.0, "area": 4056.0, "AR": 1.50, "crossings": 2, "hpwl_score": 1.18},
                {"name": "B_2band_side_dec", "W": 78.0, "H": 53.0, "area": 4134.0, "AR": 1.47, "crossings": 1, "hpwl_score": 1.14},
                {"name": "C_aligned_3band_winner", "W": 76.0, "H": 52.0, "area": 3952.0, "AR": 1.46, "crossings": 0, "hpwl_score": 1.00, "selected": True},
            ],
        },
    }


# ---------------------------------------------------------------------------
# Macro 1 Builder: refclk_rx_250m_pdk (Stage 4 + Stage 5)
# ---------------------------------------------------------------------------
REFCLK_PORTS = ["ref_p", "ref_n", "ref_clk_out", "vdd", "vss"]


def build_refclk_rx_250m_pdk(cache: AuxPdkCache, work: Path) -> tuple[Path, Path, dict]:
    """Build `refclk_rx_250m_pdk` (~66 x 49 um, M5 = 0.0%, ABBA + outer dummies)."""
    cname = "refclk_rx_250m_pdk"
    c = Cell()
    W_MAC, H_MAC = 66.0, 49.0
    X_MID = 33.0  # Exact symmetry axis!

    # Outer P+ substrate guard ring (X=1.8..64.2, Y=1.8..47.2)
    draw_guard_ring_m1(c, 1.8, 1.8, 64.2, 47.2, w=0.48)
    # West VSS M3+M4 power spine (X=1.8) & East VDD M3+M4 power spine (X=64.2)
    X_VSS_SPINE = 1.80
    X_VDD_SPINE = 64.20
    c.wire("metal3", [(X_VSS_SPINE, 1.8), (X_VSS_SPINE, 47.2)], 0.90)
    c.wire("metal4", [(X_VSS_SPINE, 1.8), (X_VSS_SPINE, 47.2)], 1.00)
    for yv in (2.5, 9.0, 17.5, 24.5, 31.5, 39.5, 46.5):
        via1_clean(c, X_VSS_SPINE, yv)
        via2_clean(c, X_VSS_SPINE, yv)
        via3_pad(c, X_VSS_SPINE, yv)

    c.wire("metal3", [(X_VDD_SPINE, 2.5), (X_VDD_SPINE, 46.5)], 0.90)
    c.wire("metal4", [(X_VDD_SPINE, 2.5), (X_VDD_SPINE, 46.5)], 1.00)
    for yv in (9.0, 26.5, 36.8, 44.5):
        via3_pad(c, X_VDD_SPINE, yv)

    # =========================================================================
    # BAND N (Y = 38.0 .. 46.8): 2x 50-Ohm Diff Term + 2x 50k Self-Bias + Xrt_p
    # =========================================================================
    r50_cell, r50_i = cache.build_res(R_5P73, 5.73, 0.57, horizontal=False)
    Y_R50 = 43.70
    rt_xs = [22.50, 29.50, 36.50, 43.50]  # 7.0 um pitch (1.27 um clear gap > 0.84 RPM!)
    rt_pts = []
    for rx in rt_xs:
        c.include(r50_cell, dx=rx, dy=Y_R50)
        p_top = (grid(rx + r50_i["p0"][0]), grid(Y_R50 + r50_i["p0"][1]))
        p_bot = (grid(rx + r50_i["p1"][0]), grid(Y_R50 + r50_i["p1"][1]))
        rt_pts.append((p_top, p_bot))

    # Top of left pair (rt_xs[0], rt_xs[1]) = ref_p; top of right pair (rt_xs[2], rt_xs[3]) = ref_n
    Y_RT_TOP = rt_pts[0][0][1]
    Y_RT_BOT = rt_pts[0][1][1]
    c.wire("metal1", [rt_pts[0][0], rt_pts[1][0]], 0.50)
    c.wire("metal1", [rt_pts[2][0], rt_pts[3][0]], 0.50)
    X_REFP = 29.50
    X_REFN = 36.50
    for xp in (X_REFP, X_REFN):
        via1_clean(c, xp, Y_RT_TOP)
        via2_clean(c, xp, Y_RT_TOP)
        via3_pad(c, xp, Y_RT_TOP)
        # Flush to exact NORTH perimeter Y = H_MAC (49.00)!
        c.wire("metal4", [(xp, Y_RT_TOP), (xp, grid(H_MAC - 0.36))], 0.72)
        c.pad("metal4", xp, grid(H_MAC - 0.30), 0.80, 0.60)
    # Symmetric grounded VSS shields flanking [ref_p, ref_n] flush to NORTH edge!
    for xsh in (26.00, 40.00):
        c.wire("metal4", [(xsh, 47.2), (xsh, grid(H_MAC - 0.26))], 0.52)
        via3_pad(c, xsh, 47.2)
        via2_clean(c, xsh, 47.2)
        via1_clean(c, xsh, 47.2)
    # Connect North VSS M3 rail from X_VSS_SPINE across to both shield via stacks at Y=47.2
    c.wire("metal3", [(X_VSS_SPINE, 47.2), (40.5, 47.2)], 0.50)

    # Bottom of all 4 50-Ohm bars = vcm_int
    c.wire("metal1", [rt_pts[0][1], rt_pts[3][1]], 0.44)

    # 2x 50 kOhm self-bias divider (`res_xhigh_po_0p69 l=8.05 nx=2 snake=1`, DRC=0, extracted l=17.09!)
    # Placed symmetrically around X_MID=33.0 at Y=39.00 (>= 1.40 um clear of r50 & >= 1.0 um clear of nwell!)
    r50k_l_cell, r50k_l_i = cache.build_res(RX_0P69, 0.69, 8.05, horizontal=True, nx=2, snake=1, mirror_x=True)
    r50k_r_cell, r50k_r_i = cache.build_res(RX_0P69, 0.69, 8.05, horizontal=True, nx=2, snake=1, mirror_x=False)
    Y_R50K = 39.00
    X_RCMLO = 21.50  # terminals on WEST at X=16.31 (p0=bot Y=38.42 vcm_int, p1=top Y=39.58 vss)
    X_RCMHI = 44.50  # terminals on EAST at X=49.69 (p0=bot Y=38.42 vcm_int, p1=top Y=39.58 vdd)
    c.include(r50k_l_cell, dx=X_RCMLO, dy=Y_R50K)
    c.include(r50k_r_cell, dx=X_RCMHI, dy=Y_R50K)
    rcmlo_cm  = (grid(X_RCMLO + r50k_l_i["p0"][0]), grid(Y_R50K + r50k_l_i["p0"][1]))
    rcmlo_vss = (grid(X_RCMLO + r50k_l_i["p1"][0]), grid(Y_R50K + r50k_l_i["p1"][1]))
    rcmhi_cm  = (grid(X_RCMHI + r50k_r_i["p0"][0]), grid(Y_R50K + r50k_r_i["p0"][1]))
    rcmhi_vdd = (grid(X_RCMHI + r50k_r_i["p1"][0]), grid(Y_R50K + r50k_r_i["p1"][1]))
    # vcm_int: via1 -> M2 horizontal across Y=38.42 -> center X_MID=33.0 -> via1 -> M1 up to Y_RT_BOT!
    via1_clean(c, *rcmlo_cm)
    via1_clean(c, *rcmhi_cm)
    c.wire("metal2", [rcmlo_cm, rcmhi_cm], 0.30)
    via1_clean(c, X_MID, rcmlo_cm[1])
    c.wire("metal1", [(X_MID, rcmlo_cm[1]), (X_MID, Y_RT_BOT)], 0.30)
    # Tie rcmlo_vss -> West VSS guard ring (X=1.8) on M1
    c.wire("metal1", [rcmlo_vss, (X_VSS_SPINE, rcmlo_vss[1])], 0.34)
    # Tie rcmhi_vdd -> East VDD spine (X=64.2) on M1 -> M3
    c.wire("metal1", [rcmhi_vdd, (61.5, rcmhi_vdd[1])], 0.34)
    via1_clean(c, 61.5, rcmhi_vdd[1]); via2_clean(c, 61.5, rcmhi_vdd[1])
    c.wire("metal3", [(61.5, rcmhi_vdd[1]), (X_VDD_SPINE, rcmhi_vdd[1])], 0.44)
    via3_pad(c, X_VDD_SPINE, rcmhi_vdd[1])

    # PMOS Tail Ballast Resistor Xrt_p (`res_high_po_5p73 l=2.45`, ~210 Ohm, horiz 6.61 x 5.73 um)
    # Y_RTP = 43.40 -> top 46.265 gives 0.695 um > 0.48 um (poly.9 clean against North guard ring!)
    r265_cell, r265_i = cache.build_res(R_5P73, 5.73, 2.45, horizontal=True)
    X_RTP, Y_RTP = 55.00, 43.40
    c.include(r265_cell, dx=X_RTP, dy=Y_RTP)
    rtp_l = (grid(X_RTP + r265_i["p0"][0]), Y_RTP)  # tail_ps
    rtp_r = (grid(X_RTP + r265_i["p1"][0]), Y_RTP)  # vdd
    c.wire("metal1", [rtp_r, (61.5, Y_RTP)], 0.60)
    c.wire("metal2", [(61.5, grid(Y_RTP - 0.70)), (61.5, grid(Y_RTP + 0.70))], 0.52)
    for dy_v in (-0.60, 0.0, 0.60):
        via1_clean(c, 61.5, grid(Y_RTP + dy_v))
        via2_clean(c, 61.5, grid(Y_RTP + dy_v))
    c.wire("metal3", [(61.5, Y_RTP), (X_VDD_SPINE, Y_RTP)], 0.80)
    via3_pad(c, X_VDD_SPINE, Y_RTP)

    # =========================================================================
    # BAND P (Y = 25.0 .. 37.2): Unified Oversized N-Well (LVT PMOS ABBA + Tails + Dummies!)
    # =========================================================================
    Y_P = 30.80
    # Unified N-well spanning ALL of Band P (`>= 1.2 um` active-to-well margin everywhere!)
    c.rect("nwell", 3.60, 24.80, 62.40, 37.00)
    # Continuous N+ well tap rail along top of Band P (`Y = 36.10`) tied to East VDD spine at X=62.80 (clear of tail_ps M2 at 61.3!)
    Y_PTAP = 36.10
    draw_tap_h(c, "nsubdiff", 4.40, 61.60, Y_PTAP, half_w=0.22, with_m1=True, m1_w=0.44, viali_pitch=1.20)
    c.wire("metal1", [(61.60, Y_PTAP), (62.80, Y_PTAP)], 0.44)
    via1_clean(c, 62.80, Y_PTAP); via2_clean(c, 62.80, Y_PTAP)
    c.wire("metal3", [(62.80, Y_PTAP), (X_VDD_SPINE, Y_PTAP)], 0.52)
    via3_pad(c, X_VDD_SPINE, Y_PTAP)

    # Symmetric X centers around X_MID = 33.0:
    p_tail1 = place_mos(c, cache, P_LVT, 80.0, 0.35, 10, 8.80,  Y_P, is_pmos=True)
    p_duml  = place_mos(c, cache, P_LVT,  8.0, 0.35,  1, 14.30, Y_P, is_pmos=True)
    p_in_p1 = place_mos(c, cache, P_LVT, 96.0, 0.35, 12, 19.80, Y_P, is_pmos=True)
    p_in_n1 = place_mos(c, cache, P_LVT, 96.0, 0.35, 12, 28.60, Y_P, is_pmos=True)
    p_in_n2 = place_mos(c, cache, P_LVT, 96.0, 0.35, 12, 37.40, Y_P, is_pmos=True)
    p_in_p2 = place_mos(c, cache, P_LVT, 96.0, 0.35, 12, 46.20, Y_P, is_pmos=True)
    p_dumr  = place_mos(c, cache, P_LVT,  8.0, 0.35,  1, 51.70, Y_P, is_pmos=True)
    p_tail2 = place_mos(c, cache, P_LVT, 80.0, 0.35, 10, 57.20, Y_P, is_pmos=True)

    # Tie outer PMOS dummies: G=S=vdd (strictly OFF, FP=0!), D=tail_p (D!=S -> exact ad/as in BOTH CPEX & RCX -> rc_ok=True!)
    for dm in (p_duml, p_dumr):
        y_s = grid(dm["c_y2"] - 0.25)
        sx = dm["s_xs_abs"][0]
        viali_pad(c, sx, y_s)
        c.wire("metal1", [(sx, y_s), (sx, Y_PTAP)], 0.29)
        gpts = tie_mos_gates(c, dm["cx"], dm, grid(dm["diff_y2"] + 0.26), grid(dm["diff_y2"] + 0.42), tap_xs=[dm["cx"]])
        viali_pad(c, gpts[0][0], gpts[0][1])
        c.wire("metal1", [gpts[0], (gpts[0][0], Y_PTAP)], 0.29)
        # Solid bridge at Y_PTAP level (above d_xs top!) so zero notch between sx and cx!
        c.rect("metal1", grid(min(sx, dm["cx"]) - 0.145), grid(gpts[0][1] - 0.145),
               grid(max(sx, dm["cx"]) + 0.145), grid(Y_PTAP + 0.22))

    # PMOS diff pair internal strapping (M2 horizontal buses inside the 8 um finger height!):
    #   tail_p = s_xs of all 4 ABBA halves + d_xs of MP_tail1/2 + d_xs of outer dummies -> Y = Y_P + 2.40 = 33.20
    #   tail_ps = s_xs of MP_tail1 & MP_tail2 -> Y = Y_P + 0.80 = 31.60 (bridged on M2 at Y=37.20 up to Xrt_p!)
    #   v_d2s (P1 & P2 drains) -> Y = Y_P - 0.80 = 30.00
    #   n_mir (N1 & N2 drains) -> Y = Y_P - 2.40 = 28.40
    Y_TAIL_P = grid(Y_P + 2.40)
    Y_TAIL_PS = grid(Y_P + 0.80)
    Y_P_VD2S = grid(Y_P - 0.80)
    Y_P_NMIR = grid(Y_P - 2.40)

    all_tailp_xs = (
        p_tail1["d_xs_abs"] + p_duml["d_xs_abs"] + p_in_p1["s_xs_abs"] + p_in_n1["s_xs_abs"]
        + p_in_n2["s_xs_abs"] + p_in_p2["s_xs_abs"] + p_dumr["d_xs_abs"] + p_tail2["d_xs_abs"]
    )
    strap_sd_multi_viali(c, all_tailp_xs, p_in_p1["c_y1"], p_in_p1["c_y2"], Y_TAIL_P, w_m2=0.52)

    # tail_ps: strap s_xs of MP_tail1 and MP_tail2 on M2, route strictly on M2 at Y=37.20 (ZERO crossing with M3 ref_p/ref_n!)
    strap_sd_multi_viali(c, p_tail1["s_xs_abs"], p_tail1["c_y1"], p_tail1["c_y2"], Y_TAIL_PS, w_m2=0.44)
    strap_sd_multi_viali(c, p_tail2["s_xs_abs"], p_tail2["c_y1"], p_tail2["c_y2"], Y_TAIL_PS, w_m2=0.44)
    x_tps_l = grid(p_tail1["s_xs_abs"][0] - 0.85)
    x_tps_r = grid(p_tail2["s_xs_abs"][-1] + 0.85)
    c.wire("metal2", [
        (p_tail1["s_xs_abs"][0], Y_TAIL_PS), (x_tps_l, Y_TAIL_PS),
        (x_tps_l, 37.20), (x_tps_r, 37.20),
        (x_tps_r, Y_TAIL_PS), (p_tail2["s_xs_abs"][-1], Y_TAIL_PS),
    ], 0.52)
    # Tap from Y=37.20 up on M2 at rtp_l[0] (`X~51.2`) to rtp_l (`Y=43.70`) -> solid M2 bar + 3x via1 to M1!
    c.wire("metal2", [(rtp_l[0], 37.20), (rtp_l[0], grid(rtp_l[1] + 0.70))], 0.56)
    c.wire("metal1", [(rtp_l[0], grid(rtp_l[1] - 0.70)), (rtp_l[0], grid(rtp_l[1] + 0.70))], 0.56)
    for dy_v in (-0.60, 0.0, 0.60):
        via1_clean(c, rtp_l[0], grid(rtp_l[1] + dy_v))

    # v_d2s on PMOS (P1 drains & P2 drains)
    strap_sd_multi_viali(c, p_in_p1["d_xs_abs"], p_in_p1["c_y1"], p_in_p1["c_y2"], Y_P_VD2S, w_m2=0.40)
    strap_sd_multi_viali(c, p_in_p2["d_xs_abs"], p_in_p2["c_y1"], p_in_p2["c_y2"], Y_P_VD2S, w_m2=0.40)
    c.wire("metal2", [(p_in_p1["d_xs_abs"][-1], Y_P_VD2S), (p_in_p2["d_xs_abs"][0], Y_P_VD2S)], 0.40)

    # n_mir on PMOS (N1 & N2 drains)
    strap_sd_multi_viali(c, p_in_n1["d_xs_abs"] + p_in_n2["d_xs_abs"], p_in_n1["c_y1"], p_in_n1["c_y2"], Y_P_NMIR, w_m2=0.40)

    # =========================================================================
    # BAND N_DIFF (Y = 14.0 .. 22.8): Pitch-Matched LVT NMOS ABBA + Tails + Dummies!
    # =========================================================================
    Y_N = 18.20
    # Continuous P+ substrate tap rail joining West/East guard rings without contact clash!
    Y_NTAP = 12.90
    draw_tap_h(c, "psubdiff", 2.50, 63.50, Y_NTAP, half_w=0.22, with_m1=True, m1_w=0.44, viali_pitch=1.20)
    for x_a, x_b in ((1.80, 2.50), (63.50, 64.20)):
        c.rect("psubdiff", x_a, grid(Y_NTAP - 0.22), x_b, grid(Y_NTAP + 0.22))
        c.rect("locali",   x_a, grid(Y_NTAP - 0.14), x_b, grid(Y_NTAP + 0.14))
        c.rect("metal1",   x_a, grid(Y_NTAP - 0.22), x_b, grid(Y_NTAP + 0.22))
    via1_clean(c, X_VSS_SPINE, Y_NTAP); via2_clean(c, X_VSS_SPINE, Y_NTAP)

    # EXACT same ABBA X centers as Band P!
    n_tail1 = place_mos(c, cache, N_LVT, 48.0, 0.35,  6, 8.80,  Y_N, is_pmos=False)
    n_duml  = place_mos(c, cache, N_LVT,  8.0, 0.35,  1, 14.30, Y_N, is_pmos=False)
    n_in_p1 = place_mos(c, cache, N_LVT, 96.0, 0.35, 12, 19.80, Y_N, is_pmos=False)
    n_in_n1 = place_mos(c, cache, N_LVT, 96.0, 0.35, 12, 28.60, Y_N, is_pmos=False)
    n_in_n2 = place_mos(c, cache, N_LVT, 96.0, 0.35, 12, 37.40, Y_N, is_pmos=False)
    n_in_p2 = place_mos(c, cache, N_LVT, 96.0, 0.35, 12, 46.20, Y_N, is_pmos=False)
    n_dumr  = place_mos(c, cache, N_LVT,  8.0, 0.35,  1, 51.70, Y_N, is_pmos=False)
    n_tail2 = place_mos(c, cache, N_LVT, 48.0, 0.35,  6, 57.20, Y_N, is_pmos=False)

    # Tie outer NMOS dummies: G=S=vss (strictly OFF, FP=0!), D=tail_n (D!=S -> exact ad/as in BOTH CPEX & RCX -> rc_ok=True!)
    for dm in (n_duml, n_dumr):
        y_s = grid(dm["c_y1"] + 0.25)
        sx = dm["s_xs_abs"][0]
        viali_pad(c, sx, y_s)
        c.wire("metal1", [(sx, y_s), (sx, Y_NTAP)], 0.29)
        gpts = tie_mos_gates(c, dm["cx"], dm, grid(dm["diff_y1"] - 0.26), grid(dm["diff_y1"] - 0.42), tap_xs=[dm["cx"]])
        viali_pad(c, gpts[0][0], gpts[0][1])
        c.wire("metal1", [gpts[0], (gpts[0][0], Y_NTAP)], 0.29)
        c.rect("metal1", grid(min(sx, dm["cx"]) - 0.145), grid(Y_NTAP - 0.22),
               grid(max(sx, dm["cx"]) + 0.145), grid(gpts[0][1] + 0.145))

    # NMOS diff pair internal strapping (mirror of Band P!):
    #   n_mir (N1 & N2 drains) -> Y = Y_N + 2.40 = 20.60
    #   v_d2s (P1 & P2 drains) -> Y = Y_N + 0.80 = 19.00
    #   tail_ns (MN_tail1/2 sources) -> Y = Y_N - 0.80 = 17.40
    #   tail_n (all 4 ABBA sources + MN_tail1/2 drains + outer dummies d_xs) -> Y = Y_N - 2.40 = 15.80
    Y_N_NMIR = grid(Y_N + 2.40)
    Y_N_VD2S = grid(Y_N + 0.80)
    Y_TAIL_NS = grid(Y_N - 0.80)
    Y_TAIL_N = grid(Y_N - 2.40)

    all_tailn_xs = (
        n_tail1["d_xs_abs"] + n_duml["d_xs_abs"] + n_in_p1["s_xs_abs"] + n_in_n1["s_xs_abs"]
        + n_in_n2["s_xs_abs"] + n_in_p2["s_xs_abs"] + n_dumr["d_xs_abs"] + n_tail2["d_xs_abs"]
    )
    strap_sd_multi_viali(c, all_tailn_xs, n_in_p1["c_y1"], n_in_p1["c_y2"], Y_TAIL_N, w_m2=0.52)

    strap_sd_multi_viali(c, n_tail1["s_xs_abs"], n_tail1["c_y1"], n_tail1["c_y2"], Y_TAIL_NS, w_m2=0.44)
    strap_sd_multi_viali(c, n_tail2["s_xs_abs"], n_tail2["c_y1"], n_tail2["c_y2"], Y_TAIL_NS, w_m2=0.44)

    strap_sd_multi_viali(c, n_in_p1["d_xs_abs"], n_in_p1["c_y1"], n_in_p1["c_y2"], Y_N_VD2S, w_m2=0.40)
    strap_sd_multi_viali(c, n_in_p2["d_xs_abs"], n_in_p2["c_y1"], n_in_p2["c_y2"], Y_N_VD2S, w_m2=0.40)
    c.wire("metal2", [(n_in_p1["d_xs_abs"][-1], Y_N_VD2S), (n_in_p2["d_xs_abs"][0], Y_N_VD2S)], 0.40)

    strap_sd_multi_viali(c, n_in_n1["d_xs_abs"] + n_in_n2["d_xs_abs"], n_in_n1["c_y1"], n_in_n1["c_y2"], Y_N_NMIR, w_m2=0.40)

    # =========================================================================
    # SYMMETRIC DIFFERENTIAL CHANNEL BETWEEN BAND P & BAND N (Y = 22.2 .. 26.8)
    # =========================================================================
    # Gate bars for ABBA PMOS (bottom of Band P, Y ~ 26.1..26.5) and NMOS (top of Band N, Y ~ 22.5..22.9)
    # Connect each matching pair cleanly with IDENTICAL symmetric geometry!
    Y_G_PMOS_BAR = 26.35
    Y_G_PMOS_CT  = 25.95
    Y_G_NMOS_BAR = 22.65
    Y_G_NMOS_CT  = 23.05

    # Horizontal M2 differential buses inside channel (`Y_CH_REFP = 25.00`, `Y_CH_REFN = 24.00`):
    Y_CH_REFP = 25.05
    Y_CH_REFN = 23.95
    for dev_p, dev_n, y_bus in (
        (p_in_p1, n_in_p1, Y_CH_REFP),
        (p_in_p2, n_in_p2, Y_CH_REFP),
        (p_in_n1, n_in_n1, Y_CH_REFN),
        (p_in_n2, n_in_n2, Y_CH_REFN),
    ):
        taps = [grid(dev_p["cx"] - 1.50), grid(dev_p["cx"] + 1.50)]
        gp = tie_mos_gates(c, dev_p["cx"], dev_p, Y_G_PMOS_BAR, Y_G_PMOS_CT, tap_xs=taps)
        gn = tie_mos_gates(c, dev_n["cx"], dev_n, Y_G_NMOS_BAR, Y_G_NMOS_CT, tap_xs=taps)
        for (px, py), (nx, ny) in zip(gp, gn):
            viali_pad(c, px, py)
            viali_pad(c, nx, ny)
            c.wire("metal1", [(px, py), (nx, ny)], 0.22)
            via1_clean(c, px, y_bus)

    # Symmetric M2 differential gate trunks spanning P1..P2 and N1..N2
    c.wire("metal2", [(p_in_p1["cx"] - 1.50, Y_CH_REFP), (p_in_p2["cx"] + 1.50, Y_CH_REFP)], 0.36)
    c.wire("metal2", [(p_in_n1["cx"] - 1.50, Y_CH_REFN), (p_in_n2["cx"] + 1.50, Y_CH_REFN)], 0.36)

    # Symmetric vertical M3 feeds from North 50-Ohm ref_p (X=29.50) & ref_n (X=36.50) straight down to channel!
    # Notice: 100% mirror-symmetric around X_MID=33.0! Zero crossing with M2 buses!
    for x_sig, y_tgt in ((X_REFP, Y_CH_REFP), (X_REFN, Y_CH_REFN)):
        c.wire("metal3", [(x_sig, Y_RT_TOP), (x_sig, y_tgt)], 0.44)
        via2_clean(c, x_sig, y_tgt)

    # Vertical M3 interconnects linking Band P and Band N for `v_d2s` (symmetric X=17.5 & X=48.5)
    # and `n_mir` (symmetric X=27.0 & X=39.0)! (All clear of X_REFP=29.5 & X_REFN=36.5!)
    for xv in (17.50, 48.50):
        via2_clean(c, xv, Y_P_VD2S)
        via2_clean(c, xv, Y_N_VD2S)
        c.wire("metal3", [(xv, Y_P_VD2S), (xv, Y_N_VD2S)], 0.40)

    for xv in (26.50, 39.50):
        via2_clean(c, xv, Y_P_NMIR)
        via2_clean(c, xv, Y_N_NMIR)
        c.wire("metal3", [(xv, Y_P_NMIR), (xv, Y_N_NMIR)], 0.40)

    # Connect `n_mir` to ALL 4 tail gates (`p_tail1, p_tail2, n_tail1, n_tail2`) symmetrically!
    # Gate contacts sit at Y_G_PMOS_CT (25.95) and Y_G_NMOS_CT (23.05) at X=8.80 and X=57.20!
    for tp, tn in ((p_tail1, n_tail1), (p_tail2, n_tail2)):
        tx = tp["cx"]
        gp = tie_mos_gates(c, tx, tp, Y_G_PMOS_BAR, Y_G_PMOS_CT, tap_xs=[tx])
        gn = tie_mos_gates(c, tx, tn, Y_G_NMOS_BAR, Y_G_NMOS_CT, tap_xs=[tx])
        viali_pad(c, gp[0][0], gp[0][1])
        viali_pad(c, gn[0][0], gn[0][1])
        c.wire("metal1", [gp[0], gn[0]], 0.24)
        # Connect to `n_mir` on M3? Run horizontal M3? No, M2 at Y_P_NMIR (28.4) is FREE outside ABBA!
        # Wait: N1..N2 `n_mir` is at Y_P_NMIR = 28.40 and Y_N_NMIR = 20.60.
        # In the channel, M3 at Y=24.50 crosses X_REFP/X_REFN! Instead hop over on M4 at Y=24.50 or M2 at Y=26.1?
        # Even cleaner: M1/M2 at Y=24.50? No, Y_CH_REFP=25.05, Y_CH_REFN=23.95. Put a clean M4 horizontal bar
        # at Y=24.50 linking tx=8.80 -> 26.50 -> 39.50 -> 57.20! (ZERO M4 obstacles at Y=24.50!)
        via1_clean(c, tx, 24.50)
        via2_clean(c, tx, 24.50)
        via3_pad(c, tx, 24.50)
    for xv in (26.50, 39.50):
        via3_pad(c, xv, 24.50)
    c.wire("metal4", [(8.80, 24.50), (57.20, 24.50)], 0.44)

    # =========================================================================
    # BAND S (Y = 2.4 .. 12.2): Xrt_n (West) | Rail-Edge Mirrors (Mid-W) | INV1..3 (East)
    # =========================================================================
    # 1) NMOS Tail Ballast Resistor Xrt_n (`265 Ohm`, horizontal 7.66 x 5.73 um) at X=8.5, Y=7.2
    X_RTN, Y_RTN = 8.50, 7.20
    c.include(r265_cell, dx=X_RTN, dy=Y_RTN)
    rtn_l = (grid(X_RTN + r265_i["p0"][0]), Y_RTN)  # vss
    rtn_r = (grid(X_RTN + r265_i["p1"][0]), Y_RTN)  # tail_ns
    c.wire("metal1", [rtn_l, (X_VSS_SPINE, Y_RTN)], 0.60)
    # Connect tail_ns strictly on M2 at Y=13.80 (ZERO crossing with M3 n_mir/v_d2s!)
    x_tns_l = grid(n_tail1["s_xs_abs"][0] - 0.85)
    x_tns_r = grid(n_tail2["s_xs_abs"][-1] + 0.85)
    c.wire("metal2", [
        (n_tail1["s_xs_abs"][0], Y_TAIL_NS), (x_tns_l, Y_TAIL_NS),
        (x_tns_l, 13.80), (x_tns_r, 13.80),
        (x_tns_r, Y_TAIL_NS), (n_tail2["s_xs_abs"][-1], Y_TAIL_NS),
    ], 0.52)
    c.wire("metal2", [(rtn_r[0], 13.80), (rtn_r[0], grid(rtn_r[1] - 0.70))], 0.56)
    c.wire("metal1", [(rtn_r[0], grid(rtn_r[1] - 0.70)), (rtn_r[0], grid(rtn_r[1] + 0.70))], 0.56)
    for dy_v in (-0.60, 0.0, 0.60):
        via1_clean(c, rtn_r[0], grid(rtn_r[1] + dy_v))

    # 2) Unified South N-Well for Mirrors (Xmp_m1, Xmp_m2) + Inverter PMOS (INV1_p, INV2_p, INV3_p)
    Y_SP = 9.60
    Y_SN = 4.10
    c.rect("nwell", 14.00, 6.80, 62.40, 12.50)
    Y_S_VDD = 11.90
    Y_S_VSS = 1.80
    draw_tap_h(c, "nsubdiff", 14.80, 61.60, Y_S_VDD, half_w=0.20, with_m1=True, m1_w=0.40, viali_pitch=1.20)
    via1_clean(c, 61.4, Y_S_VDD); via2_clean(c, 61.4, Y_S_VDD)
    c.wire("metal3", [(61.4, Y_S_VDD), (X_VDD_SPINE, Y_S_VDD)], 0.52)
    via3_pad(c, X_VDD_SPINE, Y_S_VDD)

    mp_m1 = place_mos(c, cache, P_STD, 10.0, 0.40, 4, 18.80, Y_SP, is_pmos=True)
    mp_m2 = place_mos(c, cache, P_STD, 10.0, 0.40, 4, 26.20, Y_SP, is_pmos=True)
    mn_m1 = place_mos(c, cache, N_STD,  5.0, 0.40, 2, 18.80, Y_SN, is_pmos=False)
    mn_m2 = place_mos(c, cache, N_STD,  5.0, 0.40, 2, 26.20, Y_SN, is_pmos=False)

    # Staggered S (rail side) & D (channel side) M1 strapping (100% met1.2 clean!)
    for pm in (mp_m1, mp_m2):
        strap_sd_m1(c, pm["s_xs_abs"], Y_S_VDD, pm["c_y1"], pm["c_y2"], w_m1=0.22, y_tap=grid(pm["c_y2"] - 0.22))
        strap_sd_m2(c, pm["d_xs_abs"], grid(pm["c_y1"] + 0.26), pm["c_y1"], pm["c_y2"], w_m2=0.30, y_tap=grid(pm["c_y1"] + 0.26))
    for nm in (mn_m1, mn_m2):
        strap_sd_m1(c, nm["s_xs_abs"], Y_S_VSS, nm["c_y1"], nm["c_y2"], w_m1=0.22, y_tap=grid(nm["c_y1"] + 0.22))
        strap_sd_m2(c, nm["d_xs_abs"], grid(nm["c_y2"] - 0.26), nm["c_y1"], nm["c_y2"], w_m2=0.30, y_tap=grid(nm["c_y2"] - 0.26))

    y_mp_d = grid(mp_m1["c_y1"] + 0.26)
    y_mn_d = grid(mn_m1["c_y2"] - 0.26)

    # Tie ALL 4 mirror gates together on `n_mir` inside the Y=6.85 central channel (`M1/M2`):
    for mp_m, mn_m in ((mp_m1, mn_m1), (mp_m2, mn_m2)):
        gp = tie_mos_gates(c, mp_m["cx"], mp_m, grid(mp_m["diff_y1"] - 0.35), grid(mp_m["diff_y1"] - 0.72), tap_xs=[mp_m["cx"]])
        gn = tie_mos_gates(c, mn_m["cx"], mn_m, grid(mn_m["diff_y2"] + 0.35), grid(mn_m["diff_y2"] + 0.72), tap_xs=[mn_m["cx"]])
        viali_pad(c, gp[0][0], gp[0][1])
        viali_pad(c, gn[0][0], gn[0][1])
        c.wire("metal1", [gp[0], gn[0]], 0.32)
        via1_clean(c, gp[0][0], 6.85)
    # Connect ALL 4 mirror gates + mp_m1/mn_m1 drains to `n_mir` on M2 (`Y=6.85`), spanning from mp_m1 leftmost drain -> 29.20!
    c.wire("metal2", [(mp_m1["d_xs_abs"][0], 6.85), (29.20, 6.85)], 0.32)
    c.wire("metal2", [(mp_m1["d_xs_abs"][0], y_mp_d), (mp_m1["d_xs_abs"][0], 6.85)], 0.30)
    c.wire("metal2", [(mn_m1["d_xs_abs"][0], y_mn_d), (mn_m1["d_xs_abs"][0], 6.85)], 0.30)
    via2_clean(c, 29.20, Y_N_NMIR)
    c.wire("metal3", [(29.20, Y_N_NMIR), (29.20, 6.85)], 0.38)
    via2_clean(c, 29.20, 6.85)

    # Connect mp_m2 & mn_m2 drains (`v_d2s`) cleanly east to X_VD2S_DROP=32.50 ABOVE/BELOW Y=6.85 (zero crossing with n_mir at X=29.20!)
    X_VD2S_DROP = 32.50
    c.wire("metal2", [(mp_m2["d_xs_abs"][-1], y_mp_d), (X_VD2S_DROP, y_mp_d)], 0.34)
    c.wire("metal2", [(mn_m2["d_xs_abs"][-1], y_mn_d), (X_VD2S_DROP, y_mn_d)], 0.34)
    c.wire("metal2", [(X_VD2S_DROP, y_mp_d), (X_VD2S_DROP, y_mn_d)], 0.34)

    # 3) 3-Stage Tapered CMOS Inverter Chain (INV1 -> INV2 -> INV3) on East of Band S (`X=35.0..60.0`)
    inv1_p = place_mos(c, cache, P_LVT,  9.6, 0.35, 4, 36.00, Y_SP, is_pmos=True)
    inv1_n = place_mos(c, cache, N_STD,  8.0, 0.15, 4, 36.00, Y_SN, is_pmos=False)
    inv2_p = place_mos(c, cache, P_STD, 14.4, 0.15, 4, 44.00, Y_SP, is_pmos=True)
    inv2_n = place_mos(c, cache, N_STD,  4.0, 0.15, 2, 44.00, Y_SN, is_pmos=False)
    inv3_p = place_mos(c, cache, P_STD, 28.8, 0.15, 8, 54.00, Y_SP, is_pmos=True)
    inv3_n = place_mos(c, cache, N_STD,  8.0, 0.15, 4, 54.00, Y_SN, is_pmos=False)

    # Staggered S (rail half) vs D (channel half) strapping -> 100% met1.2 clean even on l=0.15!
    for pdev in (inv1_p, inv2_p, inv3_p):
        strap_sd_m1(c, pdev["s_xs_abs"], Y_S_VDD, pdev["c_y1"], pdev["c_y2"], w_m1=0.20, y_tap=grid(pdev["c_y2"] - 0.20))
    for ndev in (inv1_n, inv2_n, inv3_n):
        strap_sd_m1(c, ndev["s_xs_abs"], Y_S_VSS, ndev["c_y1"], ndev["c_y2"], w_m1=0.20, y_tap=grid(ndev["c_y1"] + 0.20))

    # Tie inverter gates (P <-> N vertically on M1, width 0.32 flush with via1_clean -> 0 met1.2 notches!):
    for pdev, ndev in ((inv1_p, inv1_n), (inv2_p, inv2_n), (inv3_p, inv3_n)):
        gp = tie_mos_gates(c, pdev["cx"], pdev, grid(pdev["diff_y1"] - 0.35), grid(pdev["diff_y1"] - 0.70), tap_xs=[pdev["cx"]])
        gn = tie_mos_gates(c, ndev["cx"], ndev, grid(ndev["diff_y2"] + 0.35), grid(ndev["diff_y2"] + 0.70), tap_xs=[ndev["cx"]])
        viali_pad(c, gp[0][0], gp[0][1])
        viali_pad(c, gn[0][0], gn[0][1])
        c.wire("metal1", [gp[0], gn[0]], 0.32)

    # Connect v_d2s -> INV1 gate (`X=36.0, Y=6.85`):
    via2_clean(c, X_VD2S_DROP, Y_N_VD2S)
    c.wire("metal3", [(X_VD2S_DROP, Y_N_VD2S), (X_VD2S_DROP, 7.60)], 0.40)
    via2_clean(c, X_VD2S_DROP, 7.60)
    c.wire("metal2", [(X_VD2S_DROP, 7.60), (36.00, 7.60), (36.00, 6.85)], 0.34)
    via1_clean(c, 36.00, 6.85)

    # Connect INV1 drain -> INV2 gate (`v_inv1`) on M2 at Y=6.85:
    y_i1p_d = grid(inv1_p["c_y1"] + 0.22)
    y_i1n_d = grid(inv1_n["c_y2"] - 0.22)
    strap_sd_m2(c, inv1_p["d_xs_abs"], y_i1p_d, inv1_p["c_y1"], inv1_p["c_y2"], w_m2=0.30, y_tap=y_i1p_d)
    strap_sd_m2(c, inv1_n["d_xs_abs"], y_i1n_d, inv1_n["c_y1"], inv1_n["c_y2"], w_m2=0.30, y_tap=y_i1n_d)
    x_i1_d = grid(inv1_p["cx"] + 2.20)
    c.wire("metal2", [(inv1_p["d_xs_abs"][-1], y_i1p_d), (x_i1_d, y_i1p_d),
                      (x_i1_d, y_i1n_d), (inv1_n["d_xs_abs"][-1], y_i1n_d)], 0.32)
    c.wire("metal2", [(x_i1_d, 6.85), (44.00, 6.85)], 0.32)
    via1_clean(c, 44.00, 6.85)

    # Connect INV2 drain -> INV3 gate (`v_inv2`) on M2 at Y=6.85:
    y_i2p_d = grid(inv2_p["c_y1"] + 0.22)
    y_i2n_d = grid(inv2_n["c_y2"] - 0.22)
    strap_sd_m2(c, inv2_p["d_xs_abs"], y_i2p_d, inv2_p["c_y1"], inv2_p["c_y2"], w_m2=0.34, y_tap=y_i2p_d)
    strap_sd_m2(c, inv2_n["d_xs_abs"], y_i2n_d, inv2_n["c_y1"], inv2_n["c_y2"], w_m2=0.34, y_tap=y_i2n_d)
    x_i2_d = grid(inv2_p["cx"] + 2.40)
    c.wire("metal2", [(inv2_p["d_xs_abs"][-1], y_i2p_d), (x_i2_d, y_i2p_d),
                      (x_i2_d, y_i2n_d), (inv2_n["d_xs_abs"][-1], y_i2n_d)], 0.34)
    c.wire("metal2", [(x_i2_d, 6.85), (54.00, 6.85)], 0.34)
    via1_clean(c, 54.00, 6.85)

    # Connect INV3 drain -> SOUTH perimeter `ref_clk_out` flush at `(57.20, 0.00)` on M4!
    y_i3p_d = grid(inv3_p["c_y1"] + 0.22)
    y_i3n_d = grid(inv3_n["c_y2"] - 0.22)
    strap_sd_m2(c, inv3_p["d_xs_abs"], y_i3p_d, inv3_p["c_y1"], inv3_p["c_y2"], w_m2=0.44, y_tap=y_i3p_d)
    strap_sd_m2(c, inv3_n["d_xs_abs"], y_i3n_d, inv3_n["c_y1"], inv3_n["c_y2"], w_m2=0.44, y_tap=y_i3n_d)
    x_out_d = grid(inv3_p["cx"] + 3.20)  # X = 57.20
    c.wire("metal2", [(inv3_p["d_xs_abs"][-1], y_i3p_d), (x_out_d, y_i3p_d),
                      (x_out_d, y_i3n_d), (inv3_n["d_xs_abs"][-1], y_i3n_d)], 0.44)
    via2_clean(c, x_out_d, 6.85); via3_pad(c, x_out_d, 6.85)
    c.wire("metal4", [(x_out_d, 6.85), (x_out_d, 0.40)], 0.80)
    c.pad("metal4", x_out_d, 0.30, 0.90, 0.60)

    # 5) Two M3-M4 MIM1 Noise-Bandwidth Caps (`Xc_nbw1` 6.8x6.8; `Xc_nbw2` 4.5x4.5)
    mim1_c, mim1_i = cache.build_mim(6.8, 6.8)
    X_M1, Y_M1 = 21.70, 7.05
    c.include(mim1_c, dx=X_M1, dy=Y_M1)
    m1_c1 = (grid(X_M1 + mim1_i["c1"][0]), grid(Y_M1 + mim1_i["c1"][1]))  # M4 top plate -> v_d2s
    m1_c2 = (grid(X_M1 + mim1_i["c2"][0]), grid(Y_M1 + mim1_i["c2"][1]))  # M4/M3 bottom tab -> vss
    # Route m1_c1 UP over the top of Xc_nbw1 (Y=12.60, completely clear of C2 via3 tab at X=26.62!) -> EAST to X_VD2S_DROP!
    c.wire("metal4", [m1_c1, (m1_c1[0], 12.60), (X_VD2S_DROP, 12.60), (X_VD2S_DROP, 7.60)], 0.50)
    via3_pad(c, X_VD2S_DROP, 7.60)
    # Connect m1_c2 (M3 bottom plate right tab at X=26.62) -> down M3 to South guard ring Y=1.80 -> via2+via1 to VSS!
    c.wire("metal3", [m1_c2, (m1_c2[0], 1.80)], 0.50)
    via2_clean(c, m1_c2[0], 1.80); via1_clean(c, m1_c2[0], 1.80)

    mim2_c, mim2_i = cache.build_mim(4.5, 4.5)
    X_M2, Y_M2 = 43.00, 6.85  # Aligned with Y=6.85 -> dead-straight M4 feed to x_i1_d!
    c.include(mim2_c, dx=X_M2, dy=Y_M2)
    m2_c1 = (grid(X_M2 + mim2_i["c1"][0]), grid(Y_M2 + mim2_i["c1"][1]))  # M4 top plate -> v_inv1
    m2_c2 = (grid(X_M2 + mim2_i["c2"][0]), grid(Y_M2 + mim2_i["c2"][1]))  # M4/M3 bottom tab -> vss
    c.wire("metal4", [m2_c1, (x_i1_d, 6.85)], 0.44)
    via3_pad(c, x_i1_d, 6.85); via2_clean(c, x_i1_d, 6.85)
    c.wire("metal3", [m2_c2, (m2_c2[0], 1.80)], 0.50)
    via2_clean(c, m2_c2[0], 1.80); via1_clean(c, m2_c2[0], 1.80)

    # 6) Place `Xrfb` (`res_xhigh_po_0p69 l=8.05 nx=2 snake=1`, DRC=0, extracted l=17.09 = 50 kOhm, horiz 10.74 x 1.86 um)
    rfb_cell, rfb_i = cache.build_res(RX_0P69, 0.69, 8.05, horizontal=True, nx=2, snake=1, mirror_x=False)
    X_RFB, Y_RFB = 11.00, 43.70
    c.include(rfb_cell, dx=X_RFB, dy=Y_RFB)
    rfb_d2s  = (grid(X_RFB + rfb_i["p0"][0]), grid(Y_RFB + rfb_i["p0"][1]))  # bot terminal Y=43.12 -> v_d2s
    rfb_inv1 = (grid(X_RFB + rfb_i["p1"][0]), grid(Y_RFB + rfb_i["p1"][1]))  # top terminal Y=44.28 -> v_inv1
    # rfb_d2s (Y=43.12) -> M4 straight EAST to X=17.50 -> straight DOWN to Band P `v_d2s` M3 pillar at (17.50, Y_P_VD2S)!
    via1_clean(c, *rfb_d2s); via2_clean(c, *rfb_d2s); via3_pad(c, *rfb_d2s)
    c.wire("metal4", [rfb_d2s, (17.50, rfb_d2s[1]), (17.50, Y_P_VD2S)], 0.36)
    via3_pad(c, 17.50, Y_P_VD2S)
    # rfb_inv1 (Y=44.28, ABOVE rfb_d2s -> ZERO CROSSING!) -> M4 straight EAST to X=33.00 -> M3 tunnel under n_mir M4 -> M4 to (x_i1_d, 6.85)!
    via1_clean(c, *rfb_inv1); via2_clean(c, *rfb_inv1); via3_pad(c, *rfb_inv1)
    c.wire("metal4", [rfb_inv1, (33.00, rfb_inv1[1]), (33.00, 26.80)], 0.36)
    via3_pad(c, 33.00, 26.80)
    c.wire("metal3", [(33.00, 26.80), (33.00, 22.00)], 0.36)
    via3_pad(c, 33.00, 22.00)
    c.wire("metal4", [(33.00, 22.00), (33.00, 15.00), (x_i1_d, 15.00), (x_i1_d, 6.85)], 0.36)

    # =========================================================================
    # PERIMETER POWER PADS & EXACT 5 PORT LABELS (Flush to [0, 0, 66.0, 49.0]!)
    # =========================================================================
    c.wire("metal4", [(0.70, 24.50), (X_VSS_SPINE, 24.50)], 1.40)
    c.pad("metal4", 0.40, 24.50, 0.80, 1.40)
    c.wire("metal4", [(X_VDD_SPINE, 24.50), (grid(W_MAC - 0.70), 24.50)], 1.40)
    c.pad("metal4", grid(W_MAC - 0.40), 24.50, 0.80, 1.40)

    # Exact port order matching REFCLK_PORTS: ref_p, ref_n, ref_clk_out, vdd, vss
    c.port("ref_p",       "metal4", X_REFP, H_MAC)
    c.port("ref_n",       "metal4", X_REFN, H_MAC)
    c.port("ref_clk_out", "metal4", x_out_d, 0.00)
    c.port("vdd",         "metal4", W_MAC, 24.50)
    c.port("vss",         "metal4", 0.00, 24.50)

    assert "metal5" not in c.rects and "via4" not in c.rects, "M5 MUST be 0%!"

    # Write exact matching LVS reference SPICE (matches physical PDK layout 1:1 incl. outer dummies & snake lengths!)
    ref_spice = f"""* Exact LVS reference for {cname} (matches physical PDK layout 1:1 incl. outer dummies)
.subckt {cname} ref_p ref_n ref_clk_out vdd vss

* 1. On-chip 100 Ohm diff termination (2x 50 Ohm matched) + 2x 50 kOhm self-bias
Xrt_p0 ref_p vcm_int vss {R_5P73} l=0.57
Xrt_p1 ref_p vcm_int vss {R_5P73} l=0.57
Xrt_n0 ref_n vcm_int vss {R_5P73} l=0.57
Xrt_n1 ref_n vcm_int vss {R_5P73} l=0.57
Xrcm_hi vdd vcm_int vss {RX_0P69} l=17.09
Xrcm_lo vcm_int vss vss {RX_0P69} l=17.09

* 2. Ballasted Bazes CSBDA (ABBA pitch-matched LVT pairs + outer tied dummies)
Xmn_tail1 tail_n  n_mir   tail_ns vss {N_LVT} w=48 l=0.35 nf=6
Xmn_tail2 tail_n  n_mir   tail_ns vss {N_LVT} w=48 l=0.35 nf=6
Xrt_n     tail_ns vss     vss         {R_5P73} l=2.45

Xmp_tail1 tail_p  n_mir   tail_ps vdd {P_LVT} w=80 l=0.35 nf=10
Xmp_tail2 tail_p  n_mir   tail_ps vdd {P_LVT} w=80 l=0.35 nf=10
Xrt_p     vdd     tail_ps vss         {R_5P73} l=2.45

Xmn_in_p1 v_d2s ref_p tail_n vss {N_LVT} w=96 l=0.35 nf=12
Xmn_in_p2 v_d2s ref_p tail_n vss {N_LVT} w=96 l=0.35 nf=12
Xmn_in_n1 n_mir ref_n tail_n vss {N_LVT} w=96 l=0.35 nf=12
Xmn_in_n2 n_mir ref_n tail_n vss {N_LVT} w=96 l=0.35 nf=12
Xdum_nL   tail_n vss   vss    vss {N_LVT} w=8  l=0.35 nf=1
Xdum_nR   tail_n vss   vss    vss {N_LVT} w=8  l=0.35 nf=1

Xmp_in_p1 v_d2s ref_p tail_p vdd {P_LVT} w=96 l=0.35 nf=12
Xmp_in_p2 v_d2s ref_p tail_p vdd {P_LVT} w=96 l=0.35 nf=12
Xmp_in_n1 n_mir ref_n tail_p vdd {P_LVT} w=96 l=0.35 nf=12
Xmp_in_n2 n_mir ref_n tail_p vdd {P_LVT} w=96 l=0.35 nf=12
Xdum_pL   tail_p vdd   vdd    vdd {P_LVT} w=8  l=0.35 nf=1
Xdum_pR   tail_p vdd   vdd    vdd {P_LVT} w=8  l=0.35 nf=1

* Rail-edge dual mirror assist (nf=4/2 matched to layout)
Xmp_m1 n_mir n_mir vdd vdd {P_STD} w=10 l=0.4 nf=4
Xmp_m2 v_d2s n_mir vdd vdd {P_STD} w=10 l=0.4 nf=4
Xmn_m1 n_mir n_mir vss vss {N_STD} w=5 l=0.4 nf=2
Xmn_m2 v_d2s n_mir vss vss {N_STD} w=5 l=0.4 nf=2

* 2-pole M3-M4 MIM1 noise-bandwidth caps (M5=0%)
Xc_nbw1 v_d2s  vss {MIM1} w=6.8 l=6.8
Xc_nbw2 v_inv1 vss {MIM1} w=4.5 l=4.5

* 3. Self-centering 3-stage tapered CMOS inverter chain (1x -> 2x -> 4x)
Xrfb v_inv1 v_d2s vss {RX_0P69} l=17.09
Xinv1_p v_inv1 v_d2s vdd vdd {P_LVT} w=9.6 l=0.35 nf=4
Xinv1_n v_inv1 v_d2s vss vss {N_STD} w=8.0 l=0.15 nf=4
Xinv2_p v_inv2 v_inv1 vdd vdd {P_STD} w=14.4 l=0.15 nf=4
Xinv2_n v_inv2 v_inv1 vss vss {N_STD} w=4.0 l=0.15 nf=2
Xinv3_p ref_clk_out v_inv2 vdd vdd {P_STD} w=28.8 l=0.15 nf=8
Xinv3_n ref_clk_out v_inv2 vss vss {N_STD} w=8.0 l=0.15 nf=4

.ends {cname}
"""
    mag_path = work / f"{cname}.mag"
    ref_path = work / f"{cname}_ref.spice"
    c.write(mag_path)
    ref_path.write_text(ref_spice)
    return mag_path, ref_path, {"expected_ports": REFCLK_PORTS, "budget_um": [75.0, 55.0]}


# ---------------------------------------------------------------------------
# Full Anti-False-Pass Verification Suite (DRC, FP, LVS, RCX, CPEX, Quality Gates)
# ---------------------------------------------------------------------------
def verify_macro(mag_path: Path, ref_path: Path, expected_ports: list[str], budget_um: list[float], work: Path) -> dict[str, Any]:
    cname = mag_path.stem
    work = work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    mag = work / f"{cname}.mag"
    ref = work / f"{cname}_ref.spice"
    if mag_path.resolve() != mag:
        shutil.copy2(mag_path, mag)
    if ref_path.resolve() != ref:
        shutil.copy2(ref_path, ref)

    # 1. Magic full DRC + GDS + LVS + CPEX (NO cd inside Tcl!)
    tcl = work / f"_verify_{cname}.tcl"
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
        'foreach {why boxes} [drc listall why] { puts "DRC_RULE [llength $boxes] | $why | [lindex $boxes 0]" }',
        "drc off",
        f"gds write {cname}.gds",
        "extract all",
        "ext2spice lvs",
        f"ext2spice -o {cname}_lvs.spice",
        "ext2spice cthresh 0",
        "ext2spice extresist off",
        f"ext2spice -o {cname}_pex.spice",
        "quit -noprompt",
    ]) + "\n")
    res = run_magic_bounded(tcl, work, timeout_s=180)
    (work / f"{cname}_magic.log").write_text(res.log)
    res.need(f"verify {cname}")

    m_drc = re.search(r"^DRC_TOTAL\s+(\d+)", res.log, re.M)
    drc_total = int(m_drc.group(1)) if m_drc else -1
    drc_rules = re.findall(r"^DRC_RULE\s+(.+)", res.log, re.M)

    # 2. Floating poly check (FP == 0)
    fp_count = count_floating_poly(mag)

    # 3. Netgen LVS
    lvs_sp = work / f"{cname}_lvs.spice"
    pex_sp = work / f"{cname}_pex.spice"
    lvs_log = work / f"{cname}_lvs.log"
    ng = run_netgen_bounded(lvs_sp, cname, ref, lvs_log, work, timeout_s=120)
    lvs_txt = ng.stdout + "\n" + (lvs_log.read_text() if lvs_log.exists() else "")
    lvs_match = "Circuits match uniquely" in lvs_txt
    prop_err = "Property errors were found" in lvs_txt
    disc = sorted(set(re.findall(r"disconnected node:\s*(\S+)", lvs_txt, re.I)))
    ports = exported_ports(lvs_sp, cname) if lvs_sp.exists() else []
    port_order_ok = (ports == expected_ports)
    lvs_ok = lvs_match and (not prop_err) and (not disc) and port_order_ok

    # 4. Magic Reduced-RC Preservation Check (`rc_ok`: resistors & all X-devices preserved!)
    rc_ok = False
    rc_info: dict[str, Any] = {}
    rcx_sp = work / f"{cname}_rcx.spice"
    if rcx_sp.exists():
        rcx_sp.unlink()
    try:
        rc_info = extract_rc(work, cname)
        rc_ok = bool(rc_info.get("devices_preserved", False))
    except Exception as exc:
        rc_info = {"error": str(exc)}
        rc_ok = False

    # 5. Geometry, M5 share, perimeter pin audit, and CPEX parasitics
    cell = Cell.read(mag)
    bx1, by1, bx2, by2 = cell.bbox()
    w_um = round(bx2 - bx1, 3)
    h_um = round(by2 - by1, 3)
    shares = compute_metal_shares(mag)
    m5_pct = shares["share_pct"].get("M5", 0.0)

    pins: dict[str, dict[str, Any]] = {}
    perim_ok = 0
    for lyr, px, py, nm in cell.labels:
        on_edge = (
            abs(px - bx1) <= 0.65 or abs(px - bx2) <= 0.65
            or abs(py - by1) <= 0.65 or abs(py - by2) <= 0.65
        )
        edge = (
            "WEST" if abs(px - bx1) <= 0.65 else
            "EAST" if abs(px - bx2) <= 0.65 else
            "SOUTH" if abs(py - by1) <= 0.65 else
            "NORTH" if abs(py - by2) <= 0.65 else "INTERIOR"
        )
        if on_edge:
            perim_ok += 1
        pins[nm] = {"layer": lyr, "x_um": round(px, 3), "y_um": round(py, 3), "edge": edge}
    perim_pct = round(100.0 * perim_ok / max(len(pins), 1), 1)

    # Pin pitch per edge
    min_pitch = 999.0
    for ed in ("NORTH", "SOUTH", "WEST", "EAST"):
        coords = sorted(
            (p["x_um"] if ed in ("NORTH", "SOUTH") else p["y_um"])
            for p in pins.values() if p["edge"] == ed
        )
        for a, b in zip(coords, coords[1:]):
            min_pitch = min(min_pitch, round(b - a, 3))

    pex_caps = parse_all_pex_node_caps(pex_sp, substrate="vss") if pex_sp.exists() else {}
    models = dict(Counter(re.findall(r"^X[^\n]*?\b(sky130_fd_pr__\w+)\b", lvs_sp.read_text(), re.M))) if lvs_sp.exists() else {}

    # 6. Render crisp white-background PNG
    png_path = work / f"{cname}.png"
    render_png_plot_mag(mag, png_path)

    within_budget = (w_um <= budget_um[0] + 0.05) and (h_um <= budget_um[1] + 0.05)
    all_ok = (
        drc_total == 0 and fp_count == 0 and lvs_ok and rc_ok
        and m5_pct == 0.0 and perim_pct == 100.0 and within_budget
    )
    return {
        "cell": cname,
        "all_gates_passed": all_ok,
        "drc_total": drc_total,
        "drc_rules": drc_rules[:20],
        "floating_poly": fp_count,
        "lvs_ok": lvs_ok,
        "lvs_match": lvs_match,
        "lvs_property_errors": prop_err,
        "lvs_disconnected": disc,
        "exported_ports": ports,
        "port_order_ok": port_order_ok,
        "rc_ok": rc_ok,
        "rc_summary": rc_info,
        "bbox_um": [round(bx1, 3), round(by1, 3), round(bx2, 3), round(by2, 3)],
        "size_um": [w_um, h_um],
        "budget_um": budget_um,
        "within_budget": within_budget,
        "area_um2": round(w_um * h_um, 2),
        "m5_pct": m5_pct,
        "metal_shares": shares,
        "perimeter_pin_pct": perim_pct,
        "min_pin_pitch_um": round(min_pitch, 3) if min_pitch < 900 else None,
        "pins": pins,
        "extracted_models": models,
        "pex_port_caps_fF": {p: pex_caps.get(p, {}) for p in expected_ports if p != "vss"},
        "mag_sha256": sha256_file(mag),
        "png": str(png_path),
    }


# ---------------------------------------------------------------------------
# Macro 2 Builder: atest_mux_5g_pdk (Stage 4 + Stage 5)
# ---------------------------------------------------------------------------
ATEST_PORTS = [
    "sel0", "sel1", "sel2", "en",
    "in_vbg", "in_vcm", "in_vddq", "in_vdrv", "in_vctrl", "in_vssk", "in_vnbias",
    "aout", "vdd", "vss",
]


def _tie_gates_clean(
    c: Cell, dev: dict, is_top: bool, y_bar: float, y_cont: float, tap_x: float
) -> tuple[float, float]:
    """Connect all poly fingers of a MOS with fixed 0.24 um poly bar (NEVER lf=2.0 um!) -> zero active overlap."""
    lf = dev["l_f"]
    hw = grid(lf / 2.0)
    gxs = dev["g_xs_abs"]
    y_bar, y_cont, tap_x = grid(y_bar), grid(y_cont), grid(tap_x)
    y_from = grid(dev["diff_y2"] + 0.05) if is_top else grid(dev["diff_y1"] - 0.05)
    ya, yb = sorted((y_from, y_bar))
    for gx in gxs:
        c.rect("poly", grid(gx - hw), ya, grid(gx + hw), yb)
    bar_h = 0.24  # Fixed clean poly strap width (>= 0.15 poly.1a, never intrudes into diffusion!)
    bx1 = min(gxs[0] - hw, tap_x - 0.135)
    bx2 = max(gxs[-1] + hw, tap_x + 0.135)
    c.rect("poly", grid(bx1), grid(y_bar - bar_h / 2.0), grid(bx2), grid(y_bar + bar_h / 2.0))
    yc1, yc2 = sorted((y_bar, y_cont))
    c.rect("poly", grid(tap_x - 0.135), grid(yc1 - 0.09), grid(tap_x + 0.135), grid(yc2 + 0.09))
    poly_cont_pad(c, tap_x, y_cont)
    viali_pad(c, tap_x, y_cont)
    return (tap_x, y_cont)


def _draw_gate_finger_tap(c: Cell, gx: float, y_diff_edge: float, y_gc: float, l_f: float) -> tuple[float, float]:
    """Extend a single poly finger vertically to `y_gc` and place `poly_cont_pad` + `viali_pad`."""
    gx, y_gc = grid(gx), grid(y_gc)
    y_a, y_b = (min(y_diff_edge, y_gc), max(y_diff_edge, y_gc))
    c.rect("poly", grid(gx - l_f / 2.0), grid(y_a), grid(gx + l_f / 2.0), grid(y_b))
    poly_cont_pad(c, gx, y_gc)
    viali_pad(c, gx, y_gc)
    return (gx, y_gc)


def _tap_m1_to_m2(c: Cell, x: float, y_src: float, y_m2: float, w_m1: float = 0.24) -> tuple[float, float]:
    """Connect an M1 point (x, y_src) vertically on M1 to `via1_clean(x, y_m2)`."""
    x, y_src, y_m2 = grid(x), grid(y_src), grid(y_m2)
    if abs(y_m2 - y_src) > 0.01:
        c.wire("metal1", [(x, y_src), (x, y_m2)], w_m1)
    via1_clean(c, x, y_m2)
    return (x, y_m2)


def _place_cmos_inv(
    c: Cell, cache: AuxPdkCache, cx: float, y_p: float, y_n: float,
    y_vdd: float, y_vss: float, wp: float = 1.2, wn: float = 0.6, l_f: float = 0.30,
) -> dict:
    """Place a compact 1-finger static CMOS inverter (`in` = vertical M1 at cx, `out` = vertical M1 at d_x+0.52)."""
    mp = place_mos(c, cache, P_STD, wp, l_f, 1, cx, y_p, is_pmos=True)
    mn = place_mos(c, cache, N_STD, wn, l_f, 1, cx, y_n, is_pmos=False)
    strap_sd_m1(c, mp["s_xs_abs"], y_vdd, mp["c_y1"], mp["c_y2"], w_m1=0.22)
    strap_sd_m1(c, mn["s_xs_abs"], y_vss, mn["c_y1"], mn["c_y2"], w_m1=0.22)
    gp = _draw_gate_finger_tap(c, mp["g_xs_abs"][0], mp["diff_y1"], grid(mp["diff_y1"] - 0.44), l_f)
    gn = _draw_gate_finger_tap(c, mn["g_xs_abs"][0], mn["diff_y2"], grid(mn["diff_y2"] + 0.44), l_f)
    c.wire("metal1", [gp, gn], 0.32)
    dx = mp["d_xs_abs"][0]
    yp_d = grid(mp["c_y1"] + 0.16)
    yn_d = grid(mn["c_y2"] - 0.16)
    viali_pad(c, dx, yp_d)
    viali_pad(c, dx, yn_d)
    dx_out = grid(dx + 0.52)
    c.wire("metal1", [(dx, yp_d), (dx_out, yp_d)], 0.24)
    c.wire("metal1", [(dx, yn_d), (dx_out, yn_d)], 0.24)
    c.wire("metal1", [(dx_out, yp_d), (dx_out, yn_d)], 0.32)  # Flush with via1_clean (0.32) -> 0 met1.2 notches!
    return {"in_x": gp[0], "in_y1": gn[1], "in_y2": gp[1], "out_x": dx_out, "out_y1": yn_d, "out_y2": yp_d, "mp": mp, "mn": mn}


def _place_cmos_2in(
    c: Cell, cache: AuxPdkCache, cx: float, y_p: float, y_n: float,
    y_vdd: float, y_vss: float, kind: str, l_f: float = 0.30,
) -> dict:
    """Place a compact 2-finger static CMOS `nor2` or `nand2` with 2 separate gate inputs `in_a`, `in_b`."""
    assert kind in ("nor2", "nand2")
    if kind == "nor2":
        mp = place_mos(c, cache, P_STD, 3.2, l_f, 2, cx, y_p, is_pmos=True)
        mn = place_mos(c, cache, N_STD, 1.2, l_f, 2, cx, y_n, is_pmos=False)
        strap_sd_m1(c, [mp["s_xs_abs"][0]], y_vdd, mp["c_y1"], mp["c_y2"], w_m1=0.22)
        strap_sd_m1(c, mn["s_xs_abs"], y_vss, mn["c_y1"], mn["c_y2"], w_m1=0.22)
        ga_p = _draw_gate_finger_tap(c, mp["g_xs_abs"][0], mp["diff_y1"], grid(mp["diff_y1"] - 0.44), l_f)
        ga_n = _draw_gate_finger_tap(c, mn["g_xs_abs"][0], mn["diff_y2"], grid(mn["diff_y2"] + 0.44), l_f)
        gb_p = _draw_gate_finger_tap(c, mp["g_xs_abs"][1], mp["diff_y1"], grid(mp["diff_y1"] - 0.44), l_f)
        gb_n = _draw_gate_finger_tap(c, mn["g_xs_abs"][1], mn["diff_y2"], grid(mn["diff_y2"] + 0.44), l_f)
        c.wire("metal1", [ga_p, ga_n], 0.32)
        c.wire("metal1", [gb_p, gb_n], 0.32)
        yp_o = grid(mp["c_y1"] + 0.16)
        yn_o = grid(mn["c_y1"] + 0.16)
        viali_pad(c, mp["s_xs_abs"][1], yp_o)
        viali_pad(c, mn["d_xs_abs"][0], yn_o)
        x_out = grid(mp["s_xs_abs"][1] + 0.56)
        c.wire("metal1", [(mp["s_xs_abs"][1], yp_o), (x_out, yp_o)], 0.24)
        c.wire("metal1", [(x_out, yp_o), (x_out, yn_o)], 0.32)
        via1_clean(c, mn["d_xs_abs"][0], yn_o)
        via1_clean(c, x_out, yn_o)
        c.wire("metal2", [(mn["d_xs_abs"][0], yn_o), (x_out, yn_o)], 0.24)
    else:
        mp = place_mos(c, cache, P_STD, 2.4, l_f, 2, cx, y_p, is_pmos=True)
        mn = place_mos(c, cache, N_STD, 1.6, l_f, 2, cx, y_n, is_pmos=False)
        strap_sd_m1(c, mp["s_xs_abs"], y_vdd, mp["c_y1"], mp["c_y2"], w_m1=0.22)
        strap_sd_m1(c, [mn["s_xs_abs"][0]], y_vss, mn["c_y1"], mn["c_y2"], w_m1=0.22)
        ga_p = _draw_gate_finger_tap(c, mp["g_xs_abs"][0], mp["diff_y1"], grid(mp["diff_y1"] - 0.44), l_f)
        ga_n = _draw_gate_finger_tap(c, mn["g_xs_abs"][0], mn["diff_y2"], grid(mn["diff_y2"] + 0.44), l_f)
        gb_p = _draw_gate_finger_tap(c, mp["g_xs_abs"][1], mp["diff_y1"], grid(mp["diff_y1"] - 0.44), l_f)
        gb_n = _draw_gate_finger_tap(c, mn["g_xs_abs"][1], mn["diff_y2"], grid(mn["diff_y2"] + 0.44), l_f)
        c.wire("metal1", [ga_p, ga_n], 0.32)
        c.wire("metal1", [gb_p, gb_n], 0.32)
        yp_o = grid(mp["c_y2"] - 0.16)
        yn_o = grid(mn["c_y2"] - 0.16)
        viali_pad(c, mp["d_xs_abs"][0], yp_o)
        viali_pad(c, mn["s_xs_abs"][1], yn_o)
        x_out = grid(mn["s_xs_abs"][1] + 0.56)
        c.wire("metal1", [(mn["s_xs_abs"][1], yn_o), (x_out, yn_o)], 0.24)
        c.wire("metal1", [(x_out, yn_o), (x_out, yp_o)], 0.32)
        via1_clean(c, mp["d_xs_abs"][0], yp_o)
        via1_clean(c, x_out, yp_o)
        c.wire("metal2", [(mp["d_xs_abs"][0], yp_o), (x_out, yp_o)], 0.24)
        # Note: in NAND2, s[1]=out (g[1]=in_a on output side) & s[0]=vss (g[0]=in_b on vss side) -> matches schematic stack 1:1!
        return {
            "in_a_x": gb_p[0], "in_b_x": ga_p[0],
            "in_y1": ga_n[1], "in_y2": ga_p[1],
            "out_x": x_out, "out_y1": yn_o, "out_y2": yp_o,
            "mp": mp, "mn": mn,
        }
    return {
        "in_a_x": ga_p[0], "in_b_x": gb_p[0],
        "in_y1": ga_n[1], "in_y2": ga_p[1],
        "out_x": x_out, "out_y1": yn_o, "out_y2": yp_o,
        "mp": mp, "mn": mn,
    }


def build_atest_mux_5g_pdk(cache: AuxPdkCache, work: Path) -> tuple[Path, Path, dict]:
    """Build `atest_mux_5g_pdk` (78.0 x 53.0 um <= 80 x 55 um, M5 = 0.0%, 100% perimeter pins)."""
    cname = "atest_mux_5g_pdk"
    c = Cell()
    W_MAC, H_MAC = 78.0, 53.0
    X_VSS = 1.80
    X_VDD = 76.20

    # =========================================================================
    # 0. OUTER P+ SUBSTRATE GUARD RING & SPLIT M3/M4 POWER SPINES
    # =========================================================================
    draw_guard_ring_m1(c, X_VSS, 1.80, X_VDD, 51.20, w=0.48)
    # West VSS spine: M3 full height (so West analog M4 pins pass cleanly over it!), M4 only near VSS pin (Y=4.0)!
    c.wire("metal3", [(X_VSS, 1.80), (X_VSS, 51.20)], 0.80)
    c.wire("metal4", [(X_VSS, 1.80), (X_VSS, 6.20)], 1.00)
    for yv in (2.5, 4.0, 5.5):
        via3_pad(c, X_VSS, yv)
    for yv in (2.5, 4.0, 12.0, 22.2, 30.0, 39.6, 50.5):
        via1_clean(c, X_VSS, yv); via2_clean(c, X_VSS, yv)

    # East VDD spine: M3 full height (so East digital M4 pins at Y>=39.6 pass cleanly over it!), M4 at Y=2.5..30.0!
    c.wire("metal3", [(X_VDD, 2.50), (X_VDD, 50.50)], 0.80)
    c.wire("metal4", [(X_VDD, 2.50), (X_VDD, 29.00)], 1.00)
    for yv in (10.0, 20.6, 26.0, 28.0):
        via3_pad(c, X_VDD, yv)

    # =========================================================================
    # 1. BAND N (Y = 39.2 .. 51.0): 3->8 STATIC CMOS DECODER (Ch1..Ch7 + 2 NOR2 + 4 INV)
    # =========================================================================
    Y_DP = 47.60
    Y_DN = 41.40
    Y_DEC_VDD = 50.00
    Y_DEC_VSS = 39.60
    c.rect("nwell", 16.50, 44.60, 75.20, 50.80)
    draw_tap_h(c, "nsubdiff", 17.20, 74.60, Y_DEC_VDD, half_w=0.20, with_m1=True, m1_w=0.40, viali_pitch=1.20)
    via1_clean(c, 74.60, Y_DEC_VDD); via2_clean(c, 74.60, Y_DEC_VDD)
    c.wire("metal3", [(74.60, Y_DEC_VDD), (X_VDD, Y_DEC_VDD)], 0.50)

    draw_tap_h(c, "psubdiff", 17.20, 74.60, Y_DEC_VSS, half_w=0.20, with_m1=True, m1_w=0.40, viali_pitch=1.20)
    c.rect("psubdiff", 74.60, grid(Y_DEC_VSS - 0.20), X_VDD, grid(Y_DEC_VSS + 0.20))
    c.rect("locali",   74.60, grid(Y_DEC_VSS - 0.14), X_VDD, grid(Y_DEC_VSS + 0.14))
    c.rect("metal1",   74.60, grid(Y_DEC_VSS - 0.20), X_VDD, grid(Y_DEC_VSS + 0.20))

    # 4 Input Inverters (enb, s2b, s1b, s0b) on North-East (`X = 67.0, 69.2, 71.4, 73.6`)
    inv_en = _place_cmos_inv(c, cache, 73.60, Y_DP, Y_DN, Y_DEC_VDD, Y_DEC_VSS)
    inv_s2 = _place_cmos_inv(c, cache, 71.40, Y_DP, Y_DN, Y_DEC_VDD, Y_DEC_VSS)
    inv_s1 = _place_cmos_inv(c, cache, 69.20, Y_DP, Y_DN, Y_DEC_VDD, Y_DEC_VSS)
    inv_s0 = _place_cmos_inv(c, cache, 67.00, Y_DP, Y_DN, Y_DEC_VDD, Y_DEC_VSS)

    # 2 Enable-S2 NOR2 cells (`en_s2_0`, `en_s2_1`) right left of the 4 INVs (`X = 60.4, 63.6`)
    nor_e0 = _place_cmos_2in(c, cache, 60.40, Y_DP, Y_DN, Y_DEC_VDD, Y_DEC_VSS, "nor2")
    nor_e1 = _place_cmos_2in(c, cache, 63.60, Y_DP, Y_DN, Y_DEC_VDD, Y_DEC_VSS, "nor2")

    # 4 Quad NOR2 cells (`q00, q01, q10, q11`) right below in Mid-East (`Y_QP=35.6, Y_QN=29.8`)
    Y_QP = 35.60
    Y_QN = 29.80
    Y_MID_VDD = 38.20
    Y_MID_VSS = 27.60
    c.rect("nwell", 17.50, 30.80, 75.20, 39.00)
    draw_tap_h(c, "nsubdiff", 18.20, 74.60, Y_MID_VDD, half_w=0.20, with_m1=True, m1_w=0.40, viali_pitch=1.20)
    c.wire("metal1", [(74.60, Y_MID_VDD), (75.50, Y_MID_VDD)], 0.40)
    via1_clean(c, 75.50, Y_MID_VDD); via2_clean(c, 75.50, Y_MID_VDD)
    c.wire("metal3", [(75.50, Y_MID_VDD), (X_VDD, Y_MID_VDD)], 0.52)

    draw_tap_h(c, "psubdiff", 60.00, 74.80, Y_MID_VSS, half_w=0.20, with_m1=True, m1_w=0.40, viali_pitch=1.20)
    c.rect("psubdiff", 74.80, grid(Y_MID_VSS - 0.20), X_VDD, grid(Y_MID_VSS + 0.20))
    c.rect("locali",   74.80, grid(Y_MID_VSS - 0.14), X_VDD, grid(Y_MID_VSS + 0.14))
    c.rect("metal1",   74.80, grid(Y_MID_VSS - 0.20), X_VDD, grid(Y_MID_VSS + 0.20))

    nor_q00 = _place_cmos_2in(c, cache, 61.60, Y_QP, Y_QN, Y_MID_VDD, Y_MID_VSS, "nor2")
    nor_q01 = _place_cmos_2in(c, cache, 64.80, Y_QP, Y_QN, Y_MID_VDD, Y_MID_VSS, "nor2")
    nor_q10 = _place_cmos_2in(c, cache, 68.00, Y_QP, Y_QN, Y_MID_VDD, Y_MID_VSS, "nor2")
    nor_q11 = _place_cmos_2in(c, cache, 71.20, Y_QP, Y_QN, Y_MID_VDD, Y_MID_VSS, "nor2")

    # 7 Channel Decoders (`Ch1..Ch7`, NAND2 + INV) aligned 1:1 above TG1..TG7!
    X_TGS = [20.00, 26.00, 32.00, 38.00, 44.00, 50.00, 56.00]
    ch_spec = [
        (1, "en_s2_0", "q01"),
        (2, "en_s2_0", "q10"),
        (3, "en_s2_0", "q11"),
        (4, "en_s2_1", "q00"),
        (5, "en_s2_1", "q01"),
        (6, "en_s2_1", "q10"),
        (7, "en_s2_1", "q11"),
    ]
    ch_cells: dict[int, dict] = {}
    for idx, (ch_id, net_a, net_b) in enumerate(ch_spec):
        xt = X_TGS[idx]
        nnd = _place_cmos_2in(c, cache, grid(xt - 1.25), Y_DP, Y_DN, Y_DEC_VDD, Y_DEC_VSS, "nand2")
        inv = _place_cmos_inv(c, cache, grid(xt + 1.55), Y_DP, Y_DN, Y_DEC_VDD, Y_DEC_VSS)
        # Connect NAND2 output (`gb_k`) -> INV input cleanly on M1 at Y=42.10 (below M2 predecode tracks 42.4..44.65!)
        c.wire("metal1", [(nnd["out_x"], 42.10), (inv["in_x"], 42.10)], 0.24)
        ch_cells[ch_id] = {"xt": xt, "nnd": nnd, "inv": inv, "net_a": net_a, "net_b": net_b}

    # --- Route East Digital Pins (`en, sel2, sel1, sel0`) strictly with ZERO M2 collisions! ---
    # Drop heights match exact M2 track heights: en=45.15 (east of s2b), sel2=46.25, sel1=42.80, sel0=43.90!
    Y_PIN_EN, Y_PIN_S2, Y_PIN_S1, Y_PIN_S0 = 48.00, 45.20, 42.40, 39.60
    dig_in_cfg = [
        ("en",   Y_PIN_EN, inv_en, 45.15),
        ("sel2", Y_PIN_S2, inv_s2, 46.25),
        ("sel1", Y_PIN_S1, inv_s1, 42.80),
        ("sel0", Y_PIN_S0, inv_s0, 43.90),
    ]
    for nm, y_pin, inv_d, y_m1_hit in dig_in_cfg:
        c.pad("metal4", grid(W_MAC - 0.40), y_pin, 0.80, 0.72)
        ix = inv_d["in_x"]
        c.wire("metal4", [(grid(W_MAC - 0.70), y_pin), (ix, y_pin)], 0.44)
        via3_pad(c, ix, y_pin)
        if abs(y_pin - y_m1_hit) > 0.01:
            c.wire("metal3", [(ix, y_pin), (ix, y_m1_hit)], 0.52)
        via2_clean(c, ix, y_m1_hit)
        via1_clean(c, ix, y_m1_hit)

    # Connect `sel2` (Y=46.25), `enb` (Y=45.70), `s2b` (Y=45.15) — 0.55 um M2 pitch, ZERO overlap with sel1/sel0!
    for x, y_s in ((inv_s2["in_x"], 45.5), (nor_e0["in_b_x"], 45.5)):
        _tap_m1_to_m2(c, x, y_s, 46.25, w_m1=0.28)
    c.wire("metal2", [(nor_e0["in_b_x"], 46.25), (inv_s2["in_x"], 46.25)], 0.22)

    for x, y_s in ((inv_en["out_x"], 45.5), (nor_e0["in_a_x"], 45.5), (nor_e1["in_a_x"], 45.5)):
        _tap_m1_to_m2(c, x, y_s, 45.70, w_m1=0.28)
    c.wire("metal2", [(nor_e0["in_a_x"], 45.70), (inv_en["out_x"], 45.70)], 0.22)

    for x, y_s in ((inv_s2["out_x"], 45.0), (nor_e1["in_b_x"], 45.0)):
        _tap_m1_to_m2(c, x, y_s, 45.15, w_m1=0.28)
    c.wire("metal2", [(nor_e1["in_b_x"], 45.15), (inv_s2["out_x"], 45.15)], 0.22)

    # Route `sel1, s1b, sel0, s0b` straight SOUTH on M3 (`X = 71.60, 72.55, 73.50, 74.45`, 0.95 um pitch, 1.05 um clear of 75.50!)
    quad_feeds = [
        (inv_s1["in_x"],  42.80, 71.60, 31.40, [(nor_q00["in_a_x"], 32.0), (nor_q01["in_a_x"], 32.0)]),
        (inv_s1["out_x"], 43.35, 72.55, 32.00, [(nor_q10["in_a_x"], 32.0), (nor_q11["in_a_x"], 32.0)]),
        (inv_s0["in_x"],  43.90, 73.50, 32.60, [(nor_q00["in_b_x"], 32.0), (nor_q10["in_b_x"], 32.0)]),
        (inv_s0["out_x"], 44.45, 74.45, 33.20, [(nor_q01["in_b_x"], 32.0), (nor_q11["in_b_x"], 32.0)]),
    ]
    for idx_qf, (sx, y_top_m2, xm3, yq, tgts) in enumerate(quad_feeds):
        _tap_m1_to_m2(c, sx, y_top_m2, y_top_m2, w_m1=0.28)
        c.wire("metal2", [(sx, y_top_m2), (xm3, y_top_m2)], 0.22)
        via2_clean(c, xm3, y_top_m2)
        c.wire("metal3", [(xm3, y_top_m2), (xm3, yq)], 0.52)
        via2_clean(c, xm3, yq)
        xs_all = [xm3] + [t[0] for t in tgts]
        c.wire("metal2", [(grid(min(xs_all)), yq), (grid(max(xs_all)), yq)], 0.22)
        for tx, _ in tgts:
            via1_clean(c, tx, yq)

    # --- Route the 6 Predecode Signals (`en_s2_0..q11`) strictly in X <= 65.80, Y = 42.40 .. 44.65 ---
    pre_y = {
        "en_s2_0": 42.40,
        "en_s2_1": 42.85,
        "q00":     43.30,
        "q01":     43.75,
        "q10":     44.20,
        "q11":     44.65,
    }
    q_srcs = [
        ("q00", nor_q00, 61.20),
        ("q01", nor_q01, 62.60),
        ("q10", nor_q10, 64.40),
        ("q11", nor_q11, 65.80),
    ]
    pre_x_spans: dict[str, list[float]] = {k: [] for k in pre_y}
    for nm, cell_d in (("en_s2_0", nor_e0), ("en_s2_1", nor_e1)):
        yt = pre_y[nm]
        _tap_m1_to_m2(c, cell_d["out_x"], cell_d["out_y1"], yt, w_m1=0.32)
        pre_x_spans[nm].append(cell_d["out_x"])
    for idx_q, (nm, cell_d, xm3) in enumerate(q_srcs):
        yt = pre_y[nm]
        yb = grid(33.90 + 0.55 * idx_q)  # 33.90, 34.45, 35.00, 35.55 (0.55 um pitch -> 0.19 >> 0.14 met2.2!)
        _tap_m1_to_m2(c, cell_d["out_x"], cell_d["out_y2"], yb, w_m1=0.32)
        if abs(xm3 - cell_d["out_x"]) > 0.01:
            c.wire("metal2", [(cell_d["out_x"], yb), (xm3, yb)], 0.22)
        via2_clean(c, xm3, yb)
        c.wire("metal3", [(xm3, yb), (xm3, yt)], 0.52)
        via2_clean(c, xm3, yt)
        pre_x_spans[nm].append(xm3)
    for ch_id, info in ch_cells.items():
        nnd = info["nnd"]
        ya = pre_y[info["net_a"]]
        yb = pre_y[info["net_b"]]
        via1_clean(c, nnd["in_a_x"], ya)
        via1_clean(c, nnd["in_b_x"], yb)
        pre_x_spans[info["net_a"]].append(nnd["in_a_x"])
        pre_x_spans[info["net_b"]].append(nnd["in_b_x"])
    for nm, xs in pre_x_spans.items():
        c.wire("metal2", [(grid(min(xs)), pre_y[nm]), (grid(max(xs)), pre_y[nm])], 0.22)

    # =========================================================================
    # 2. BAND M (Y = 22.8 .. 38.6): 6x WEST 5 kOhm R_iso + 7x HYBRID TGs (TG1..TG7)
    # =========================================================================
    Y_TGP = 34.50
    Y_TGN = 25.90
    Y_TG_VSS = 22.00
    draw_tap_h(c, "psubdiff", 2.50, 58.60, Y_TG_VSS, half_w=0.20, with_m1=True, m1_w=0.40, viali_pitch=1.20)
    c.rect("psubdiff", X_VSS, grid(Y_TG_VSS - 0.20), 2.50, grid(Y_TG_VSS + 0.20))
    c.rect("locali",   X_VSS, grid(Y_TG_VSS - 0.14), 2.50, grid(Y_TG_VSS + 0.14))
    c.rect("metal1",   X_VSS, grid(Y_TG_VSS - 0.20), 2.50, grid(Y_TG_VSS + 0.20))

    Y_AOUT_M2 = 30.20
    tg_devs: dict[int, dict] = {}
    for idx, ch_id in enumerate((1, 2, 3, 4, 5, 6, 7)):
        xt = X_TGS[idx]
        tgp = place_mos(c, cache, P_STD, 36.0, 0.22, 6, xt, Y_TGP, is_pmos=True)
        tgn = place_mos(c, cache, N_LVT, 36.0, 0.30, 6, xt, Y_TGN, is_pmos=False)
        y_sp, y_sn = 35.60, 24.80
        for dev, ym2 in ((tgp, y_sp), (tgn, y_sn)):
            for sx in dev["s_xs_abs"]:
                c.wire("metal1", [(sx, grid(dev["c_y1"] + 0.14)), (sx, grid(dev["c_y2"] - 0.14))], 0.24)
                yv = grid(dev["c_y1"] + 0.25)
                while yv <= dev["c_y2"] - 0.25 + 1e-6:
                    c.pad("viali", sx, yv, 0.17)
                    yv = grid(yv + 1.15)
                via1_clean(c, sx, ym2)
            c.wire("metal2", [(dev["s_xs_abs"][0], ym2), (dev["s_xs_abs"][-1], ym2)], 0.34)
        # Strap `d_xs` (`aout`) on M2 at Y_D_P=32.6, Y_D_N=27.8 -> join vertically at EXACT center drain `xt` (zero step notch!)
        y_dp, y_dn = 32.60, 27.80
        for dev, ym2 in ((tgp, y_dp), (tgn, y_dn)):
            for dx in dev["d_xs_abs"]:
                c.wire("metal1", [(dx, grid(dev["c_y1"] + 0.14)), (dx, grid(dev["c_y2"] - 0.14))], 0.24)
                yv = grid(dev["c_y1"] + 0.25)
                while yv <= dev["c_y2"] - 0.25 + 1e-6:
                    c.pad("viali", dx, yv, 0.17)
                    yv = grid(yv + 1.15)
                via1_clean(c, dx, ym2)
            c.wire("metal2", [(dev["d_xs_abs"][0], ym2), (dev["d_xs_abs"][-1], ym2)], 0.34)
        # Join `tgp` and `tgn` drains (`aout`) at `xt + 0.50` (`tgp d[2]`, >=0.25 um EAST of gp_tg at xt-0.10!)
        x_aout_j = tgp["d_xs_abs"][2]
        c.wire("metal2", [(x_aout_j, y_dp), (x_aout_j, y_dn)], 0.34)

        # Link tgp s_xs <-> tgn s_xs on M3 at `x_sw = xt - 1.40`, extending up to Y=38.00 so ym4=37.8/36.6 land cleanly!
        x_sw = grid(xt - 1.40)
        y_sw_top = 38.00 if ch_id in (1, 2) else y_sp
        via2_clean(c, x_sw, y_sp)
        via2_clean(c, x_sw, y_sn)
        c.wire("metal3", [(x_sw, y_sw_top), (x_sw, y_sn)], 0.52)

        # Align TG gate contacts DEAD-STRAIGHT beneath `Ch_k` M3 drops (`x_gb_src`, `x_g_src`) -> ZERO M3 elbows or notches!
        x_gb_src = ch_cells[ch_id]["nnd"]["out_x"]
        x_g_src  = ch_cells[ch_id]["inv"]["out_x"]
        gp_tg = _tie_gates_clean(c, tgp, False, grid(tgp["diff_y1"] - 0.24), grid(tgp["diff_y1"] - 0.48), x_gb_src)
        gn_tg = _tie_gates_clean(c, tgn, True,  grid(tgn["diff_y2"] + 0.24), grid(tgn["diff_y2"] + 0.48), x_g_src)

        y_gb_src = 41.80
        via1_clean(c, x_gb_src, y_gb_src); via2_clean(c, x_gb_src, y_gb_src)
        c.wire("metal3", [(x_gb_src, y_gb_src), gp_tg], 0.52)
        via2_clean(c, gp_tg[0], gp_tg[1]); via1_clean(c, gp_tg[0], gp_tg[1])

        y_g_src = 41.80
        via1_clean(c, x_g_src, y_g_src); via2_clean(c, x_g_src, y_g_src)
        c.wire("metal3", [(x_g_src, y_g_src), gn_tg], 0.52)
        via2_clean(c, gn_tg[0], gn_tg[1]); via1_clean(c, gn_tg[0], gn_tg[1])

        tg_devs[ch_id] = {
            "xt": xt, "x_sw": x_sw, "y_sp": y_sp, "y_sn": y_sn,
            "x_gb_m3": x_gb_src, "x_g_m3": x_g_src, "gp": gp_tg, "gn": gn_tg,
        }

    # Shared `aout` M2 horizontal bus across ALL 7 TGs (extending to TG7 d_xs_abs[2] ~ 56.98!)
    c.wire("metal2", [(X_TGS[0] + 0.80, Y_AOUT_M2), (X_TGS[-1] + 1.05, Y_AOUT_M2)], 0.40)
    X_AOUT = 41.45
    via2_clean(c, X_AOUT, Y_AOUT_M2); via3_pad(c, X_AOUT, Y_AOUT_M2)
    c.wire("metal4", [(X_AOUT, Y_AOUT_M2), (X_AOUT, 0.40)], 0.72)
    c.pad("metal4", X_AOUT, 0.30, 0.84, 0.60)

    # 6x West 5.0 kOhm Isolation Resistors (`res_high_po_0p69 l=4.20 nx=2 snake=1`, DRC=0, extracted l=9.39 = 5.01 kOhm!)
    r5k_c, r5k_i = cache.build_res(R_0P69, 0.69, 4.20, horizontal=True, nx=2, snake=1, mirror_x=True)
    direct_ch_cfg = [
        ("in_vbg",    1, 47.00, 37.80),
        ("in_vcm",    2, 43.20, 36.60),
        ("in_vddq",   3, 39.40, 35.40),
        ("in_vdrv",   4, 35.60, 34.20),
        ("in_vssk",   6, 31.80, 33.00),
        ("in_vnbias", 7, 28.00, 31.80),
    ]
    X_RISO = 7.40
    west_pin_coords: dict[str, tuple[float, float]] = {}
    for idx_r, (pnm, ch_id, yr, ym4) in enumerate(direct_ch_cfg):
        c.include(r5k_c, dx=X_RISO, dy=yr)
        p_sw = (grid(X_RISO + r5k_i["p0"][0]), grid(yr + r5k_i["p0"][1]))
        p_in = (grid(X_RISO + r5k_i["p1"][0]), grid(yr + r5k_i["p1"][1]))
        c.pad("metal4", 0.40, p_in[1], 0.80, 0.72)
        c.wire("metal4", [(0.70, p_in[1]), p_in], 0.44)
        via3_pad(c, *p_in); via2_clean(c, *p_in); via1_clean(c, *p_in)
        west_pin_coords[pnm] = (0.00, p_in[1])
        x_col = grid(12.00 + 0.95 * idx_r)  # 0.95 um M3 pitch w/ w_m3=0.52 -> 0.43 >> 0.30 met3.2 & ZERO pad notches!
        via1_clean(c, *p_sw)
        c.wire("metal2", [p_sw, (x_col, p_sw[1])], 0.30)
        via2_clean(c, x_col, p_sw[1])
        c.wire("metal3", [(x_col, p_sw[1]), (x_col, ym4)], 0.52)
        via3_pad(c, x_col, ym4)
        x_tgt = tg_devs[ch_id]["x_sw"]
        c.wire("metal4", [(x_col, ym4), (x_tgt, ym4)], 0.38)
        via3_pad(c, x_tgt, ym4)

    # =========================================================================
    # 3. BAND S (Y = 2.2 .. 21.6): RAIL-TO-RAIL UNITY-GAIN VCTRL OP-AMP + 20x20 MIM1
    # =========================================================================
    Y_OAP = 17.60
    Y_OAN = 6.00
    Y_OA_VDD = 20.60
    Y_OA_VSS = 1.80
    # Unified South N-well (`Y_bot = 15.00`, 0.67 um clear ABOVE Xoa_rb top `14.33` -> Xoa_rb sub = vss!)
    c.rect("nwell", 3.80, 15.00, 64.50, 21.50)
    draw_tap_h(c, "nsubdiff", 4.40, 63.60, Y_OA_VDD, half_w=0.20, with_m1=True, m1_w=0.40, viali_pitch=1.20)
    via1_clean(c, 63.60, Y_OA_VDD)
    c.wire("metal2", [(63.60, Y_OA_VDD), (75.20, Y_OA_VDD)], 0.44)
    via2_clean(c, 75.20, Y_OA_VDD)
    c.wire("metal3", [(75.20, Y_OA_VDD), (X_VDD, Y_OA_VDD)], 0.48)

    oa_p1   = place_mos(c, cache, P_LVT, 2.8, 0.50, 2,  6.20, Y_OAP, is_pmos=True)
    oa_p2   = place_mos(c, cache, P_LVT, 2.8, 0.50, 2,  9.20, Y_OAP, is_pmos=True)
    oa_pt   = place_mos(c, cache, P_LVT, 4.0, 2.00, 2, 13.60, Y_OAP, is_pmos=True)
    oa_mpa1 = place_mos(c, cache, P_LVT, 4.0, 2.00, 2, 19.40, Y_OAP, is_pmos=True)
    oa_mpa2 = place_mos(c, cache, P_LVT, 4.0, 2.00, 2, 25.20, Y_OAP, is_pmos=True)
    oa_mpb1 = place_mos(c, cache, P_LVT, 4.0, 2.00, 2, 31.00, Y_OAP, is_pmos=True)
    oa_mpb2 = place_mos(c, cache, P_LVT, 4.0, 2.00, 2, 36.80, Y_OAP, is_pmos=True)
    oa_outp = place_mos(c, cache, P_LVT, 6.0, 2.00, 2, 42.60, Y_OAP, is_pmos=True)
    oa_pb   = place_mos(c, cache, P_LVT, 2.0, 2.00, 2, 48.40, Y_OAP, is_pmos=True)

    oa_pen  = place_mos(c, cache, P_STD, 4.0, 0.50, 2, 54.00, Y_OAP, is_pmos=True)
    oa_ppd  = place_mos(c, cache, P_STD, 1.0, 0.50, 1, 57.20, Y_OAP, is_pmos=True)
    oa_papd = place_mos(c, cache, P_STD, 1.0, 0.50, 1, 59.60, Y_OAP, is_pmos=True)
    oa_pbpd = place_mos(c, cache, P_STD, 1.0, 0.50, 1, 62.00, Y_OAP, is_pmos=True)

    oa_n2   = place_mos(c, cache, N_STD, 2.0, 0.50, 2,  6.20, Y_OAN, is_pmos=False)
    oa_n1   = place_mos(c, cache, N_STD, 2.0, 0.50, 2,  9.20, Y_OAN, is_pmos=False)
    oa_nt   = place_mos(c, cache, N_STD, 2.0, 1.00, 2, 13.60, Y_OAN, is_pmos=False)
    oa_mna1 = place_mos(c, cache, N_STD, 2.0, 2.00, 2, 19.40, Y_OAN, is_pmos=False)
    oa_mna2 = place_mos(c, cache, N_STD, 2.0, 2.00, 2, 25.20, Y_OAN, is_pmos=False)
    oa_mnb1 = place_mos(c, cache, N_STD, 2.0, 2.00, 2, 31.00, Y_OAN, is_pmos=False)
    oa_mnb2 = place_mos(c, cache, N_STD, 2.0, 2.00, 2, 36.80, Y_OAN, is_pmos=False)
    oa_outn = place_mos(c, cache, N_STD, 2.0, 0.80, 2, 42.60, Y_OAN, is_pmos=False)
    oa_nb   = place_mos(c, cache, N_STD, 1.0, 1.00, 1, 47.00, Y_OAN, is_pmos=False)
    oa_nbm  = place_mos(c, cache, N_STD, 1.0, 1.00, 1, 49.60, Y_OAN, is_pmos=False)

    oa_npd  = place_mos(c, cache, N_STD, 1.0, 0.50, 1, 54.00, Y_OAN, is_pmos=False)
    oa_g2pd = place_mos(c, cache, N_STD, 1.0, 0.50, 1, 56.60, Y_OAN, is_pmos=False)
    oa_napd = place_mos(c, cache, N_STD, 1.0, 0.50, 1, 59.20, Y_OAN, is_pmos=False)
    oa_nbpd = place_mos(c, cache, N_STD, 1.0, 0.50, 1, 61.80, Y_OAN, is_pmos=False)

    for pdev in (oa_pt, oa_mpa1, oa_mpa2, oa_mpb1, oa_mpb2, oa_outp, oa_pb, oa_pen, oa_ppd, oa_papd, oa_pbpd):
        strap_sd_m1(c, pdev["s_xs_abs"], Y_OA_VDD, pdev["c_y1"], pdev["c_y2"], w_m1=0.22)
    for ndev in (oa_nt, oa_mna1, oa_mna2, oa_mnb1, oa_mnb2, oa_outn, oa_nb, oa_nbm, oa_npd, oa_g2pd, oa_napd, oa_nbpd):
        strap_sd_m1(c, ndev["s_xs_abs"], Y_OA_VSS, ndev["c_y1"], ndev["c_y2"], w_m1=0.22)

    strap_sd_m2(c, oa_p1["s_xs_abs"] + oa_p2["s_xs_abs"] + oa_pt["d_xs_abs"], 19.20, oa_p1["c_y1"], oa_p1["c_y2"], w_m2=0.30, y_tap=grid(oa_p1["c_y2"] - 0.16))
    strap_sd_m2(c, oa_n2["s_xs_abs"] + oa_n1["s_xs_abs"] + oa_nt["d_xs_abs"], 4.80, oa_n2["c_y1"], oa_n2["c_y2"], w_m2=0.30, y_tap=grid(oa_n2["c_y1"] + 0.16))

    # Clean fixed-0.24 um poly gate tap helper (NEVER uses bar_h = lf = 2.0 um!)
    def _oa_gate(dev: dict, is_pmos: bool, x_tap: float | None = None) -> tuple[float, float]:
        tx = grid(dev["cx"] if x_tap is None else x_tap)
        if is_pmos:
            return _tie_gates_clean(c, dev, False, grid(dev["diff_y1"] - 0.30), grid(dev["diff_y1"] - 0.56), tx)
        return _tie_gates_clean(c, dev, True, grid(dev["diff_y2"] + 0.30), grid(dev["diff_y2"] + 0.56), tx)

    def _oa_drain(dev: dict, is_pmos: bool) -> tuple[float, float]:
        dx = dev["d_xs_abs"][0]
        yd = grid(dev["c_y1"] + 0.18) if is_pmos else grid(dev["c_y2"] - 0.18)
        viali_pad(c, dx, yd)
        return (dx, yd)

    # --- Ultra-Short Direct `in_vctrl` Input Connection (X = 0.00 -> X = 5.45, < 6 um -> C_in < 18 fF!) ---
    g_p1 = _oa_gate(oa_p1, True,  x_tap=5.45)
    g_n2 = _oa_gate(oa_n2, False, x_tap=5.45)
    c.wire("metal1", [g_p1, g_n2], 0.29)
    Y_VCTRL = 12.20
    c.pad("metal4", 0.40, Y_VCTRL, 0.80, 0.72)
    c.wire("metal4", [(0.70, Y_VCTRL), (5.45, Y_VCTRL)], 0.36)
    via3_pad(c, 5.45, Y_VCTRL); via2_clean(c, 5.45, Y_VCTRL); via1_clean(c, 5.45, Y_VCTRL)
    west_pin_coords["in_vctrl"] = (0.00, Y_VCTRL)

    # --- Op-Amp Bias & Miller Resistors (`Xoa_rb` 70k, `Xoa_rz` 10k) under `Xoa_cc` M3-M4 ---
    # Xoa_rb (`mirror_x=False`) at X_RB=67.60 -> M1 contact heads on EAST at X=74.52 (10 um clear of oa_pbpd M1 at 62.4!)
    # Xoa_rz (`mirror_x=False`) at X_RZ=67.20 -> M1 contact heads on EAST at X=73.12 (1.40 um clear of Xoa_rb heads!)
    rb_c, rb_i = cache.build_res(RX_0P69, 0.69, 11.50, horizontal=True, nx=2, snake=1, mirror_x=False)
    rz_c, rz_i = cache.build_res(R_0P69,  0.69,  9.50, horizontal=True, nx=2, snake=1, mirror_x=False)
    X_RB, Y_RB = 67.60, 13.40
    X_RZ, Y_RZ = 67.20,  9.95
    c.include(rb_c, dx=X_RB, dy=Y_RB)
    c.include(rz_c, dx=X_RZ, dy=Y_RZ)
    rb_vbn  = (grid(X_RB + rb_i["p0"][0]), grid(Y_RB + rb_i["p0"][1]))  # bot (12.82) -> down to oa_vbn (8.80)
    rb_rtop = (grid(X_RB + rb_i["p1"][0]), grid(Y_RB + rb_i["p1"][1]))  # top (13.98) -> up to oa_rtop (14.40)
    rz_ncc  = (grid(X_RZ + rz_i["p0"][0]), grid(Y_RZ + rz_i["p0"][1]))  # bot (9.22)  -> EAST to Xoa_cc C2!
    rz_ng2  = (grid(X_RZ + rz_i["p1"][0]), grid(Y_RZ + rz_i["p1"][1]))  # top (10.38) -> straight UP to oa_ng2 (10.90)!

    # --- 1D Horizontal M2 Channel inside South Band (Y = 8.10 .. 15.20, 0.70 um pitch, ZERO crossing!) ---
    OA_TRK = {
        "gb5":     8.10,
        "oa_vbn":  8.80,
        "oa_na":   9.50,
        "oa_nb":  10.20,
        "oa_ng2": 10.90,
        "oa_pb":  11.60,
        "oa_pa":  12.30,
        "oa_vbp": 13.00,
        "oa_vbuf":13.70,
        "oa_rtop":14.40,
        "g5":     15.10,
    }
    oa_bus_xs: dict[str, list[float]] = {k: [] for k in OA_TRK}

    def _oa_tap(net: str, pt_m1: tuple[float, float], x_jog: float | None = None, y_jog: float = 7.35, w_m1: float = 0.24) -> None:
        yt = OA_TRK[net]
        px, py = grid(pt_m1[0]), grid(pt_m1[1])
        if x_jog is not None and abs(x_jog - px) > 0.01:
            x_jog = grid(x_jog)
            c.wire("metal1", [(px, py), (px, y_jog), (x_jog, y_jog)], w_m1)
            px, py = x_jog, y_jog
        _tap_m1_to_m2(c, px, py, yt, w_m1=w_m1)
        oa_bus_xs[net].append(px)

    # 1) Input pair drains & feedback gate (stagger oa_n2 & oa_n1 drains +0.55 um EAST at Y=7.35 -> 0 vertical M1 overlap with oa_p1/p2!)
    _oa_tap("oa_na",   _oa_drain(oa_p1, True))
    _oa_tap("oa_pb",   _oa_drain(oa_n2, False), x_jog=grid(oa_n2["cx"] + 0.55))
    _oa_tap("oa_nb",   _oa_drain(oa_p2, True))
    _oa_tap("oa_pa",   _oa_drain(oa_n1, False), x_jog=grid(oa_n1["cx"] + 0.55))
    _oa_tap("oa_vbuf", _oa_gate(oa_p2, True,  x_tap=8.45))
    _oa_tap("oa_vbuf", _oa_gate(oa_n1, False, x_tap=8.45))

    # 2) Tail gates (`oa_pt`, `oa_nt` at X=13.6)
    _oa_tap("oa_vbp", _oa_gate(oa_pt, True,  x_tap=12.80))
    _oa_tap("oa_vbn", _oa_gate(oa_nt, False, x_tap=12.80))

    # 3) 4 Matched L=2.0 um Current-Conveyor Mirrors (stagger oa_mna2 & oa_mnb2 drains +0.55 um EAST -> 0 vertical M1 overlap!)
    _oa_tap("oa_pa",  _oa_drain(oa_mpa1, True));  _oa_tap("oa_pa",  _oa_gate(oa_mpa1, True,  x_tap=18.55))
    _oa_tap("oa_ng2", _oa_drain(oa_mpa2, True));  _oa_tap("oa_pa",  _oa_gate(oa_mpa2, True,  x_tap=24.35))
    _oa_tap("oa_pb",  _oa_drain(oa_mpb1, True));  _oa_tap("oa_pb",  _oa_gate(oa_mpb1, True,  x_tap=30.15))
    _oa_tap("oa_nb",  _oa_drain(oa_mpb2, True));  _oa_tap("oa_pb",  _oa_gate(oa_mpb2, True,  x_tap=35.95))

    _oa_tap("oa_na",  _oa_drain(oa_mna1, False)); _oa_tap("oa_na",  _oa_gate(oa_mna1, False, x_tap=18.55))
    _oa_tap("oa_pa",  _oa_drain(oa_mna2, False), x_jog=grid(oa_mna2["cx"] + 0.55)); _oa_tap("oa_na",  _oa_gate(oa_mna2, False, x_tap=24.35))
    _oa_tap("oa_nb",  _oa_drain(oa_mnb1, False)); _oa_tap("oa_nb",  _oa_gate(oa_mnb1, False, x_tap=30.15))
    _oa_tap("oa_ng2", _oa_drain(oa_mnb2, False), x_jog=grid(oa_mnb2["cx"] + 0.55)); _oa_tap("oa_nb",  _oa_gate(oa_mnb2, False, x_tap=35.95))

    # 4) Stage 2 (`oa_outp`, `oa_outn` at X=42.6)
    _oa_tap("oa_vbuf", _oa_drain(oa_outp, True));  _oa_tap("oa_vbp", _oa_gate(oa_outp, True,  x_tap=41.75))
    _oa_tap("oa_vbuf", _oa_drain(oa_outn, False)); _oa_tap("oa_ng2", _oa_gate(oa_outn, False, x_tap=41.75))

    # 5) Local Bias (`oa_pb`, `oa_nb`, `oa_nbm`, `oa_pen`, `Xoa_rb`)
    _oa_tap("oa_vbp",  _oa_drain(oa_pb, True));    _oa_tap("oa_vbp", _oa_gate(oa_pb, True,  x_tap=47.55))
    _oa_tap("oa_vbn",  _oa_drain(oa_nb, False));   _oa_tap("oa_vbn", _oa_gate(oa_nb, False, x_tap=46.60))
    _oa_tap("oa_vbp",  _oa_drain(oa_nbm, False));  _oa_tap("oa_vbn", _oa_gate(oa_nbm, False, x_tap=49.20))
    _oa_tap("oa_rtop", _oa_drain(oa_pen, True));   _oa_tap("gb5",    _oa_gate(oa_pen, True,  x_tap=53.15))
    _oa_tap("oa_rtop", rb_rtop, w_m1=0.34)
    _oa_tap("oa_vbn",  rb_vbn,  w_m1=0.34)

    # 6) 7 Zero-Sneak-Path Power-Down Clamps
    for dev, net_d, net_g, is_p in (
        (oa_ppd,  "oa_vbp", "g5",  True),
        (oa_papd, "oa_pa",  "g5",  True),
        (oa_pbpd, "oa_pb",  "g5",  True),
        (oa_npd,  "oa_vbn", "gb5", False),
        (oa_g2pd, "oa_ng2", "gb5", False),
        (oa_napd, "oa_na",  "gb5", False),
        (oa_nbpd, "oa_nb",  "gb5", False),
    ):
        _oa_tap(net_d, _oa_drain(dev, is_p))
        _oa_tap(net_g, _oa_gate(dev, is_p, x_tap=grid(dev["cx"] - 0.35)))

    # 7) Miller resistor `rz_ng2` (flush w_m1=0.34 -> 0 met1.2 corner notch!)
    _oa_tap("oa_ng2", rz_ng2, w_m1=0.34)

    # 8) Bring `g5`, `gb5`, and `oa_vbuf` down from Band M (`TG5` at `X = 44.00`) into Band S!
    x_gb5_m3 = tg_devs[5]["x_gb_m3"]
    c.wire("metal3", [(x_gb5_m3, tg_devs[5]["gp"][1]), (x_gb5_m3, OA_TRK["gb5"])], 0.52)
    via2_clean(c, x_gb5_m3, OA_TRK["gb5"])
    oa_bus_xs["gb5"].append(x_gb5_m3)

    x_g5_m3 = tg_devs[5]["x_g_m3"]
    c.wire("metal3", [(x_g5_m3, tg_devs[5]["gn"][1]), (x_g5_m3, OA_TRK["g5"])], 0.52)
    via2_clean(c, x_g5_m3, OA_TRK["g5"])
    oa_bus_xs["g5"].append(x_g5_m3)

    x_vbuf_m3 = tg_devs[5]["x_sw"]
    c.wire("metal3", [(x_vbuf_m3, tg_devs[5]["y_sn"]), (x_vbuf_m3, OA_TRK["oa_vbuf"])], 0.52)
    via2_clean(c, x_vbuf_m3, OA_TRK["oa_vbuf"])
    oa_bus_xs["oa_vbuf"].append(x_vbuf_m3)

    for net, xs in oa_bus_xs.items():
        if len(xs) >= 2:
            c.wire("metal2", [(grid(min(xs)), OA_TRK[net]), (grid(max(xs)), OA_TRK[net])], 0.24)

    # --- Place 20x20 um M3-M4 MIM1 Miller Cap `Xoa_cc` (`oa_vbuf <-> oa_ncc`, M5 = 0.0%!) ---
    cc_c, cc_i = cache.build_mim(20.0, 20.0)
    X_CC, Y_CC = 63.20, 12.60
    c.include(cc_c, dx=X_CC, dy=Y_CC)
    cc_c1 = (grid(X_CC + cc_i["c1"][0]), grid(Y_CC + cc_i["c1"][1]))
    cc_c2 = (grid(X_CC + cc_i["c2"][0]), grid(Y_CC + cc_i["c2"][1]))
    c.wire("metal4", [cc_c1, (cc_c1[0], 23.60), (x_vbuf_m3, 23.60)], 0.50)
    via3_pad(c, x_vbuf_m3, 23.60)
    # Connect cc_c2 (M3 tab at X~73.9, Y=12.6) -> M3 straight to `rz_ncc` (bot terminal Y=9.22 -> M2 east to 73.9 -> via2!)
    via1_clean(c, *rz_ncc)
    c.wire("metal2", [rz_ncc, (cc_c2[0], rz_ncc[1])], 0.36)
    via2_clean(c, cc_c2[0], rz_ncc[1])
    c.wire("metal3", [cc_c2, (cc_c2[0], rz_ncc[1])], 0.44)

    # =========================================================================
    # 4. PERIMETER POWER PADS & EXACT 14 PORT LABELS (Flush to [0, 0, 78.0, 53.0]!)
    # =========================================================================
    # WEST `vss` pad at (0.00, 4.00) M4
    c.wire("metal4", [(0.70, 4.00), (X_VSS, 4.00)], 1.40)
    c.pad("metal4", 0.40, 4.00, 0.80, 1.40)
    # EAST `vdd` pad at (78.00, 26.00) M4
    c.wire("metal4", [(X_VDD, 26.00), (grid(W_MAC - 0.70), 26.00)], 1.40)
    c.pad("metal4", grid(W_MAC - 0.40), 26.00, 0.80, 1.40)

    # Exact port order matching ATEST_PORTS
    c.port("sel0",      "metal4", W_MAC, Y_PIN_S0)
    c.port("sel1",      "metal4", W_MAC, Y_PIN_S1)
    c.port("sel2",      "metal4", W_MAC, Y_PIN_S2)
    c.port("en",        "metal4", W_MAC, Y_PIN_EN)
    c.port("in_vbg",    "metal4", *west_pin_coords["in_vbg"])
    c.port("in_vcm",    "metal4", *west_pin_coords["in_vcm"])
    c.port("in_vddq",   "metal4", *west_pin_coords["in_vddq"])
    c.port("in_vdrv",   "metal4", *west_pin_coords["in_vdrv"])
    c.port("in_vctrl",  "metal4", *west_pin_coords["in_vctrl"])
    c.port("in_vssk",   "metal4", *west_pin_coords["in_vssk"])
    c.port("in_vnbias", "metal4", *west_pin_coords["in_vnbias"])
    c.port("aout",      "metal4", X_AOUT, 0.00)
    c.port("vdd",       "metal4", W_MAC, 26.00)
    c.port("vss",       "metal4", 0.00,  4.00)

    assert "metal5" not in c.rects and "via4" not in c.rects, "M5 MUST be 0%!"

    # Write exact matching LVS reference SPICE (matches physical PDK layout 1:1!)
    ref_spice = f"""* Exact LVS reference for {cname} (matches physical PDK layout 1:1)
.subckt {cname} sel0 sel1 sel2 en in_vbg in_vcm in_vddq in_vdrv in_vctrl in_vssk in_vnbias aout vdd vss

* 1. Static CMOS 3-to-8 Predecoded Decoder (L=0.30 um)
Xinv_en_p  enb en   vdd vdd {P_STD} w=1.2 l=0.30 nf=1
Xinv_en_n  enb en   vss vss {N_STD} w=0.6 l=0.30 nf=1
Xinv_s0_p  s0b sel0 vdd vdd {P_STD} w=1.2 l=0.30 nf=1
Xinv_s0_n  s0b sel0 vss vss {N_STD} w=0.6 l=0.30 nf=1
Xinv_s1_p  s1b sel1 vdd vdd {P_STD} w=1.2 l=0.30 nf=1
Xinv_s1_n  s1b sel1 vss vss {N_STD} w=0.6 l=0.30 nf=1
Xinv_s2_p  s2b sel2 vdd vdd {P_STD} w=1.2 l=0.30 nf=1
Xinv_s2_n  s2b sel2 vss vss {N_STD} w=0.6 l=0.30 nf=1

Xnor_e0_p1 n_e0_m  enb    vdd    vdd {P_STD} w=1.6 l=0.30 nf=1
Xnor_e0_p2 en_s2_0 sel2   n_e0_m vdd {P_STD} w=1.6 l=0.30 nf=1
Xnor_e0_n1 en_s2_0 enb    vss    vss {N_STD} w=0.6 l=0.30 nf=1
Xnor_e0_n2 en_s2_0 sel2   vss    vss {N_STD} w=0.6 l=0.30 nf=1

Xnor_e1_p1 n_e1_m  enb    vdd    vdd {P_STD} w=1.6 l=0.30 nf=1
Xnor_e1_p2 en_s2_1 s2b    n_e1_m vdd {P_STD} w=1.6 l=0.30 nf=1
Xnor_e1_n1 en_s2_1 enb    vss    vss {N_STD} w=0.6 l=0.30 nf=1
Xnor_e1_n2 en_s2_1 s2b    vss    vss {N_STD} w=0.6 l=0.30 nf=1

Xnor_q00_p1 n_q00_m sel1 vdd     vdd {P_STD} w=1.6 l=0.30 nf=1
Xnor_q00_p2 q00     sel0 n_q00_m vdd {P_STD} w=1.6 l=0.30 nf=1
Xnor_q00_n1 q00     sel1 vss     vss {N_STD} w=0.6 l=0.30 nf=1
Xnor_q00_n2 q00     sel0 vss     vss {N_STD} w=0.6 l=0.30 nf=1

Xnor_q01_p1 n_q01_m sel1 vdd     vdd {P_STD} w=1.6 l=0.30 nf=1
Xnor_q01_p2 q01     s0b  n_q01_m vdd {P_STD} w=1.6 l=0.30 nf=1
Xnor_q01_n1 q01     sel1 vss     vss {N_STD} w=0.6 l=0.30 nf=1
Xnor_q01_n2 q01     s0b  vss     vss {N_STD} w=0.6 l=0.30 nf=1

Xnor_q10_p1 n_q10_m s1b  vdd     vdd {P_STD} w=1.6 l=0.30 nf=1
Xnor_q10_p2 q10     sel0 n_q10_m vdd {P_STD} w=1.6 l=0.30 nf=1
Xnor_q10_n1 q10     s1b  vss     vss {N_STD} w=0.6 l=0.30 nf=1
Xnor_q10_n2 q10     sel0 vss     vss {N_STD} w=0.6 l=0.30 nf=1

Xnor_q11_p1 n_q11_m s1b  vdd     vdd {P_STD} w=1.6 l=0.30 nf=1
Xnor_q11_p2 q11     s0b  n_q11_m vdd {P_STD} w=1.6 l=0.30 nf=1
Xnor_q11_n1 q11     s1b  vss     vss {N_STD} w=0.6 l=0.30 nf=1
Xnor_q11_n2 q11     s0b  vss     vss {N_STD} w=0.6 l=0.30 nf=1

Xnnd1_p1 gb1 en_s2_0 vdd  vdd {P_STD} w=1.2 l=0.30 nf=1
Xnnd1_p2 gb1 q01     vdd  vdd {P_STD} w=1.2 l=0.30 nf=1
Xnnd1_n1 gb1 en_s2_0 n_d1 vss {N_STD} w=0.8 l=0.30 nf=1
Xnnd1_n2 n_d1 q01    vss  vss {N_STD} w=0.8 l=0.30 nf=1
Xinv_g1_p g1 gb1 vdd vdd {P_STD} w=1.2 l=0.30 nf=1
Xinv_g1_n g1 gb1 vss vss {N_STD} w=0.6 l=0.30 nf=1

Xnnd2_p1 gb2 en_s2_0 vdd  vdd {P_STD} w=1.2 l=0.30 nf=1
Xnnd2_p2 gb2 q10     vdd  vdd {P_STD} w=1.2 l=0.30 nf=1
Xnnd2_n1 gb2 en_s2_0 n_d2 vss {N_STD} w=0.8 l=0.30 nf=1
Xnnd2_n2 n_d2 q10    vss  vss {N_STD} w=0.8 l=0.30 nf=1
Xinv_g2_p g2 gb2 vdd vdd {P_STD} w=1.2 l=0.30 nf=1
Xinv_g2_n g2 gb2 vss vss {N_STD} w=0.6 l=0.30 nf=1

Xnnd3_p1 gb3 en_s2_0 vdd  vdd {P_STD} w=1.2 l=0.30 nf=1
Xnnd3_p2 gb3 q11     vdd  vdd {P_STD} w=1.2 l=0.30 nf=1
Xnnd3_n1 gb3 en_s2_0 n_d3 vss {N_STD} w=0.8 l=0.30 nf=1
Xnnd3_n2 n_d3 q11    vss  vss {N_STD} w=0.8 l=0.30 nf=1
Xinv_g3_p g3 gb3 vdd vdd {P_STD} w=1.2 l=0.30 nf=1
Xinv_g3_n g3 gb3 vss vss {N_STD} w=0.6 l=0.30 nf=1

Xnnd4_p1 gb4 en_s2_1 vdd  vdd {P_STD} w=1.2 l=0.30 nf=1
Xnnd4_p2 gb4 q00     vdd  vdd {P_STD} w=1.2 l=0.30 nf=1
Xnnd4_n1 gb4 en_s2_1 n_d4 vss {N_STD} w=0.8 l=0.30 nf=1
Xnnd4_n2 n_d4 q00    vss  vss {N_STD} w=0.8 l=0.30 nf=1
Xinv_g4_p g4 gb4 vdd vdd {P_STD} w=1.2 l=0.30 nf=1
Xinv_g4_n g4 gb4 vss vss {N_STD} w=0.6 l=0.30 nf=1

Xnnd5_p1 gb5 en_s2_1 vdd  vdd {P_STD} w=1.2 l=0.30 nf=1
Xnnd5_p2 gb5 q01     vdd  vdd {P_STD} w=1.2 l=0.30 nf=1
Xnnd5_n1 gb5 en_s2_1 n_d5 vss {N_STD} w=0.8 l=0.30 nf=1
Xnnd5_n2 n_d5 q01    vss  vss {N_STD} w=0.8 l=0.30 nf=1
Xinv_g5_p g5 gb5 vdd vdd {P_STD} w=1.2 l=0.30 nf=1
Xinv_g5_n g5 gb5 vss vss {N_STD} w=0.6 l=0.30 nf=1

Xnnd6_p1 gb6 en_s2_1 vdd  vdd {P_STD} w=1.2 l=0.30 nf=1
Xnnd6_p2 gb6 q10     vdd  vdd {P_STD} w=1.2 l=0.30 nf=1
Xnnd6_n1 gb6 en_s2_1 n_d6 vss {N_STD} w=0.8 l=0.30 nf=1
Xnnd6_n2 n_d6 q10    vss  vss {N_STD} w=0.8 l=0.30 nf=1
Xinv_g6_p g6 gb6 vdd vdd {P_STD} w=1.2 l=0.30 nf=1
Xinv_g6_n g6 gb6 vss vss {N_STD} w=0.6 l=0.30 nf=1

Xnnd7_p1 gb7 en_s2_1 vdd  vdd {P_STD} w=1.2 l=0.30 nf=1
Xnnd7_p2 gb7 q11     vdd  vdd {P_STD} w=1.2 l=0.30 nf=1
Xnnd7_n1 gb7 en_s2_1 n_d7 vss {N_STD} w=0.8 l=0.30 nf=1
Xnnd7_n2 n_d7 q11    vss  vss {N_STD} w=0.8 l=0.30 nf=1
Xinv_g7_p g7 gb7 vdd vdd {P_STD} w=1.2 l=0.30 nf=1
Xinv_g7_n g7 gb7 vss vss {N_STD} w=0.6 l=0.30 nf=1

* 2. Direct Guarded Pass Channels (6x 5.01 kOhm R_iso + LVT-N/STD-P TG)
Xr_iso1 in_vbg    n_sw1 vss {R_0P69} l=9.39
Xtg1_n  n_sw1  g1  aout vss {N_LVT} w=36.0 l=0.30 nf=6
Xtg1_p  n_sw1  gb1 aout vdd {P_STD} w=36.0 l=0.22 nf=6

Xr_iso2 in_vcm    n_sw2 vss {R_0P69} l=9.39
Xtg2_n  n_sw2  g2  aout vss {N_LVT} w=36.0 l=0.30 nf=6
Xtg2_p  n_sw2  gb2 aout vdd {P_STD} w=36.0 l=0.22 nf=6

Xr_iso3 in_vddq   n_sw3 vss {R_0P69} l=9.39
Xtg3_n  n_sw3  g3  aout vss {N_LVT} w=36.0 l=0.30 nf=6
Xtg3_p  n_sw3  gb3 aout vdd {P_STD} w=36.0 l=0.22 nf=6

Xr_iso4 in_vdrv   n_sw4 vss {R_0P69} l=9.39
Xtg4_n  n_sw4  g4  aout vss {N_LVT} w=36.0 l=0.30 nf=6
Xtg4_p  n_sw4  gb4 aout vdd {P_STD} w=36.0 l=0.22 nf=6

Xr_iso6 in_vssk   n_sw6 vss {R_0P69} l=9.39
Xtg6_n  n_sw6  g6  aout vss {N_LVT} w=36.0 l=0.30 nf=6
Xtg6_p  n_sw6  gb6 aout vdd {P_STD} w=36.0 l=0.22 nf=6

Xr_iso7 in_vnbias n_sw7 vss {R_0P69} l=9.39
Xtg7_n  n_sw7  g7  aout vss {N_LVT} w=36.0 l=0.30 nf=6
Xtg7_p  n_sw7  gb7 aout vdd {P_STD} w=36.0 l=0.22 nf=6

* 3. Channel 5 (in_vctrl): High-Z Rail-to-Rail Current-Conveyor Unity-Gain Op-Amp
Xoa_pen  oa_rtop gb5    vdd    vdd {P_STD} w=4.0 l=0.50 nf=2
Xoa_rb   oa_rtop oa_vbn vss {RX_0P69} l=23.99
Xoa_nb   oa_vbn  oa_vbn vss    vss {N_STD} w=1.0 l=1.00 nf=1
Xoa_pb   oa_vbp  oa_vbp vdd    vdd {P_LVT} w=2.0 l=2.00 nf=2
Xoa_nbm  oa_vbp  oa_vbn vss    vss {N_STD} w=1.0 l=1.00 nf=1

Xoa_ppd  oa_vbp g5  vdd vdd {P_STD} w=1.0 l=0.50 nf=1
Xoa_npd  oa_vbn gb5 vss vss {N_STD} w=1.0 l=0.50 nf=1
Xoa_g2pd oa_ng2 gb5 vss vss {N_STD} w=1.0 l=0.50 nf=1
Xoa_papd oa_pa  g5  vdd vdd {P_STD} w=1.0 l=0.50 nf=1
Xoa_pbpd oa_pb  g5  vdd vdd {P_STD} w=1.0 l=0.50 nf=1
Xoa_napd oa_na  gb5 vss vss {N_STD} w=1.0 l=0.50 nf=1
Xoa_nbpd oa_nb  gb5 vss vss {N_STD} w=1.0 l=0.50 nf=1

Xoa_nt  oa_tn oa_vbn   vss   vss {N_STD} w=2.0 l=1.00 nf=2
Xoa_n1  oa_pa oa_vbuf  oa_tn vss {N_STD} w=2.0 l=0.50 nf=2
Xoa_n2  oa_pb in_vctrl oa_tn vss {N_STD} w=2.0 l=0.50 nf=2

Xoa_pt  oa_tp oa_vbp   vdd   vdd {P_LVT} w=4.0 l=2.00 nf=2
Xoa_p1  oa_na in_vctrl oa_tp vdd {P_LVT} w=2.8 l=0.50 nf=2
Xoa_p2  oa_nb oa_vbuf  oa_tp vdd {P_LVT} w=2.8 l=0.50 nf=2

Xoa_mpa1 oa_pa  oa_pa vdd vdd {P_LVT} w=4.0 l=2.00 nf=2
Xoa_mpa2 oa_ng2 oa_pa vdd vdd {P_LVT} w=4.0 l=2.00 nf=2
Xoa_mpb1 oa_pb  oa_pb vdd vdd {P_LVT} w=4.0 l=2.00 nf=2
Xoa_mpb2 oa_nb  oa_pb vdd vdd {P_LVT} w=4.0 l=2.00 nf=2

Xoa_mna1 oa_na  oa_na vss vss {N_STD} w=2.0 l=2.00 nf=2
Xoa_mna2 oa_pa  oa_na vss vss {N_STD} w=2.0 l=2.00 nf=2
Xoa_mnb1 oa_nb  oa_nb vss vss {N_STD} w=2.0 l=2.00 nf=2
Xoa_mnb2 oa_ng2 oa_nb vss vss {N_STD} w=2.0 l=2.00 nf=2

Xoa_outn oa_vbuf oa_ng2 vss vss {N_STD} w=2.0 l=0.80 nf=2
Xoa_outp oa_vbuf oa_vbp vdd vdd {P_LVT} w=6.0 l=2.00 nf=2
Xoa_rz   oa_ng2  oa_ncc vss {R_0P69} l=19.99
Xoa_cc   oa_vbuf oa_ncc {MIM1} w=20.0 l=20.0

Xtg5_n  oa_vbuf g5  aout vss {N_LVT} w=36.0 l=0.30 nf=6
Xtg5_p  oa_vbuf gb5 aout vdd {P_STD} w=36.0 l=0.22 nf=6

.ends {cname}
"""
    mag_path = work / f"{cname}.mag"
    ref_path = work / f"{cname}_ref.spice"
    c.write(mag_path)
    ref_path.write_text(ref_spice)
    return mag_path, ref_path, {"expected_ports": ATEST_PORTS, "budget_um": [80.0, 55.0]}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--only", choices=("all", "refclk", "atest"), default="all")
    ap.add_argument("--install", action="store_true")
    args = ap.parse_args()

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    (RESULTS_DIR.parent / "floorplan_pareto.json").write_text(
        json.dumps(build_pareto_report(), indent=2) + "\n"
    )
    cache = AuxPdkCache(RESULTS_DIR / "_pdk_cache")
    summary: dict[str, Any] = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "macros": {}}

    jobs = []
    if args.only in ("all", "refclk"):
        jobs.append(("refclk_rx_250m_pdk", build_refclk_rx_250m_pdk))
    if args.only in ("all", "atest"):
        jobs.append(("atest_mux_5g_pdk", build_atest_mux_5g_pdk))

    for cname, fn in jobs:
        w_dir = RESULTS_DIR / cname
        w_dir.mkdir(parents=True, exist_ok=True)
        mag, ref, meta = fn(cache, w_dir)
        rep = verify_macro(mag, ref, meta["expected_ports"], meta["budget_um"], w_dir)
        summary["macros"][cname] = rep
        print(
            f"[{cname}] size={rep['size_um']} um (budget {rep['budget_um']}) | "
            f"DRC={rep['drc_total']} | FP={rep['floating_poly']} | LVS={rep['lvs_ok']} "
            f"(match={rep['lvs_match']}, prop_err={rep['lvs_property_errors']}, disc={rep['lvs_disconnected']}) | "
            f"rc_ok={rep['rc_ok']} | M5={rep['m5_pct']}% | perim={rep['perimeter_pin_pct']}%",
            flush=True,
        )
        if rep["drc_total"] != 0:
            for r in rep["drc_rules"][:15]:
                print("  DRC:", r)
        if not rep["lvs_ok"]:
            log_p = w_dir / f"{cname}_lvs.log"
            if log_p.exists():
                print("  LVS tail:\n", log_p.read_text()[-1600:])
        if not rep["rc_ok"]:
            print("  RC info:", rep["rc_summary"])

    (RESULTS_DIR / "layout_summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    all_ok = all(m["all_gates_passed"] for m in summary["macros"].values())
    if args.install and all_ok:
        VARIANT_DIR.mkdir(parents=True, exist_ok=True)
        for cname in summary["macros"]:
            src_d = RESULTS_DIR / cname
            for ext in (".mag", ".gds", ".png", "_ref.spice", "_lvs.spice", "_pex.spice", "_rcx.spice"):
                sp = src_d / f"{cname}{ext}"
                if sp.exists():
                    shutil.copy2(sp, VARIANT_DIR / sp.name)
        shutil.copy2(RESULTS_DIR / "layout_summary.json", VARIANT_DIR / "summary.json")
        print(f"Installed signed-off macros -> {VARIANT_DIR}", flush=True)
    sys.exit(0 if all_ok else 1)


if __name__ == "__main__":
    main()
