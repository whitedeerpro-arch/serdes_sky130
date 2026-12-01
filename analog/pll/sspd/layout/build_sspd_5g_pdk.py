#!/usr/bin/env python3
"""Build symmetric 100% SKY130A PDK physical layout for `sspd_5g_pdk`.

Implements `sspd_5g_pdk` from `analog/pll/sspd/spice/sspd_5g_pdk.spice`:
  - Bottom 2 flipped center-VDD-abutted `sky130_fd_sc_hd` standard-cell rows
    (`sspd_ctrl` + `sspd_pulser`, 24 real PDK standard cells + tap cells).
  - Upper symmetric 3-column analog array with continuous NWELL, P+/N+ guard rings,
    and dedicated top M3-M4 MIM cap bay (`Xcac_p`, `Xcac_n`, `Xcsp`, `Xcsn`, `Xcdum`).
  - Conflict-free automated HV router (M2 vertical lanes + M3 horizontal tracks +
    M4 MIM drops; strictly M5 = 0% so chip-top M5 power routing is unblocked).
  - Mandatory signoff: Magic full `DRC = 0`, Netgen `LVS = MATCH` (0 property errors,
    0 disconnected nodes, all 13 ports exported), Magic CPEX (`cthresh 0.01`), GDS export,
    and high-res PNG render.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

REPO = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "verification/layout"))
from geometry import Cell, pdk_device  # noqa: E402
import magicutil as mu  # noqa: E402
from serdes_flow.layout.pdk import load_pdk_config  # noqa: E402

_PDK = load_pdk_config()
PDK_ROOT = _PDK.root
SC_MAG_DIR = _PDK.path / "libs.ref/sky130_fd_sc_hd/mag"
SC_SPICE = _PDK.stdcell_spice
DUT_SPICE = REPO / "analog/pll/sspd/spice/sspd_5g_pdk.spice"
PRIM_SPICE = REPO / "analog/common/devices/spice/sky130_primitives.spice"
PFET_LVT_SPICE = REPO / "analog/common/devices/spice/sky130_pfet_lvt.spice"

SITE_W = 0.46
ROW_H = 2.72
CELL_SITES = {
    "tapvpwrvgnd_1": 1,
    "and4_1": 7,
    "inv_1": 3,
    "inv_2": 3,
    "inv_4": 5,
    "buf_4": 6,
    "nand2_1": 3,
    "dfrtp_1": 20,
    "dlygate4sd1_1": 7,
    "dlygate4sd3_1": 8,
}

# Verified sky130_fd_sc_hd local pin offsets (x, y) in unflipped row (y in [0, 2.72])
SC_PINS = {
    "and4_1":        {"A": (0.23, 1.19), "B": (1.15, 0.85), "C": (1.61, 1.19), "D": (2.07, 1.19), "X": (2.99, 1.19)},
    "inv_1":         {"A": (0.445, 1.19), "Y": (0.905, 1.53)},
    "inv_2":         {"A": (0.23, 1.19), "Y": (0.69, 1.53)},
    "inv_4":         {"A": (0.23, 1.19), "Y": (2.07, 1.19)},
    "buf_4":         {"A": (0.235, 1.19), "X": (1.615, 1.19)},
    "nand2_1":       {"B": (0.225, 1.19), "Y": (0.685, 0.85), "A": (1.145, 1.19)},
    "dfrtp_1":       {"CLK": (0.235, 1.53), "D": (1.61, 1.53), "RESET_B": (7.49, 0.85), "Q": (8.965, 1.53)},
    "dlygate4sd1_1": {"A": (0.225, 1.53), "X": (2.55, 1.87)},
    "dlygate4sd3_1": {"A": (0.23, 1.53), "X": (3.47, 1.53)},
}


def grid(x: float) -> float:
    return round(round(x / 0.005) * 0.005, 3)


def load_sc(name: str) -> Cell:
    c = Cell.read(SC_MAG_DIR / f"sky130_fd_sc_hd__{name}.mag")
    c.rects.pop("comment", None)
    c.rects.pop("checkpaint", None)
    c.labels.clear()
    return c


def clean_prim(work: Path, name: str, model: str, params: dict) -> Cell:
    p = dict(params)
    p.setdefault("topc", 1)
    p.setdefault("botc", 0)
    c = pdk_device(work, name, model, p)
    c.rects.pop("checkpaint", None)
    return c


def draw_mim(work: Path, name: str, w_um: float, l_um: float) -> Cell:
    mag = work / f"{name}.mag"
    mu.new_cell(mag)
    tcl = work / f"{name}.tcl"
    tcl.write_text(
        f"drc off\nload {name}\nbox values 0 0 0 0\n"
        f"set p [dict merge [sky130::sky130_fd_pr__cap_mim_m3_1_defaults] "
        f"[dict create w {w_um} l {l_um} nx 1 ny 1 stack 0]]\n"
        f"sky130::sky130_fd_pr__cap_mim_m3_1_draw $p\nsave {name}\nquit -noprompt\n"
    )
    res = mu.run_magic(tcl, work)
    (work / f"{name}.log").write_text(res.log)
    res.need(name)
    mc = Cell.read(mag)
    mc.rects.pop("checkpaint", None)
    mc.labels.clear()
    return mc


def via3(c: Cell, x: float, y: float) -> None:
    gx, gy = grid(x), grid(y)
    c.pad("metal3", gx, gy, 0.52)
    c.pad("via3", gx, gy, 0.32)
    c.pad("metal4", gx, gy, 0.52)


def via_stack_13(c: Cell, x: float, y: float) -> None:
    gx, gy = grid(x), grid(y)
    c.via1(gx, gy)
    c.via2(gx, gy)


def draw_guard_strip_h(c: Cell, x1: float, x2: float, y: float, is_nwell: bool) -> None:
    dl = "nsubdiff" if is_nwell else "psubdiff"
    cl = "nsubdiffcont" if is_nwell else "psubdiffcont"
    x1g, x2g, yg = grid(x1), grid(x2), grid(y)
    c.rect(dl, grid(x1g - 0.20), grid(yg - 0.20), grid(x2g + 0.20), grid(yg + 0.20))
    c.rect("locali", grid(x1g - 0.16), grid(yg - 0.16), grid(x2g + 0.16), grid(yg + 0.16))
    xc = grid(x1g + 0.25)
    idx = 0
    while xc <= x2g - 0.25 + 1e-6:
        c.pad(cl, xc, yg, 0.17)
        if idx % 2 == 0:
            c.pad("viali", xc, yg, 0.17)
            c.pad("metal1", xc, yg, 0.36)
        xc = grid(xc + 0.50)
        idx += 1


def draw_guard_wall_v(c: Cell, x: float, y1: float, y2: float, is_nwell: bool) -> None:
    dl = "nsubdiff" if is_nwell else "psubdiff"
    cl = "nsubdiffcont" if is_nwell else "psubdiffcont"
    xg, y1g, y2g = grid(x), grid(min(y1, y2)), grid(max(y1, y2))
    c.rect(dl, grid(xg - 0.20), y1g, grid(xg + 0.20), y2g)
    c.rect("locali", grid(xg - 0.16), y1g, grid(xg + 0.16), y2g)
    yc = grid(y1g + 0.35)
    while yc <= y2g - 0.35 + 1e-6:
        c.pad(cl, xg, yc, 0.17)
        yc = grid(yc + 0.50)


def prim_info(prim: Cell, dx: float, dy: float, is_pmos: bool, mirror_y: bool = False) -> dict:
    df = "pdiff" if is_pmos else "ndiff"
    ct = "pdiffc" if is_pmos else "ndiffc"
    sds = sorted({grid((r[0] + r[2]) / 2.0 + dx) for r in prim.rects[ct]})
    x_min = grid(min(r[0] for r in prim.rects[df]) + dx)
    x_max = grid(max(r[2] for r in prim.rects[df]) + dx)
    # Transform y of diffusion with mirror_y
    ys_d = []
    for r in prim.rects[df]:
        y1, y2 = (-r[3], -r[1]) if mirror_y else (r[1], r[3])
        ys_d.extend([grid(y1 + dy), grid(y2 + dy)])
    y_min, y_max = min(ys_d), max(ys_d)
    # Find actual metal1 gate bar y range (exclude S/D stripes)
    g_pts = []
    for _, gx, gy, lbl in prim.labels:
        if lbl == "G":
            g_pts.append((grid(dx + gx), grid(dy - gy if mirror_y else dy + gy)))
    g_pts.sort()
    return dict(dx=dx, dy=dy, sds=sds, x_min=x_min, x_max=x_max,
                y_min=y_min, y_max=y_max, g_pts=g_pts, mirror_y=mirror_y)


class HVRouter:
    """Conflict-free HV router (M2 vertical + M3 horizontal + M4 vertical jumpers, M5 = 0%).

    Allocates guaranteed-non-overlapping M3 horizontal tracks and M2 vertical lanes
    respecting exact SKY130A DRC spacing rules and MIM capm.11 keepouts.
    """

    def __init__(self, cell: Cell):
        self.c = cell
        # Occupied rectangles per layer: list of (net, x1, y1, x2, y2)
        self.occ: dict[str, list[tuple[str, float, float, float, float]]] = {
            "metal1": [], "metal2": [], "metal3": [], "metal4": [], "via2": [], "via3": [],
        }
        # Exact M3 horizontal track y-coordinates (strictly >= 0.75 um spacing -> >0.40 um M3 gap!)
        self.m3_tracks: list[float] = (
            [0.40, 1.18, 1.96, 2.74, 3.52, 4.30, 5.08]
            + [6.00, 6.78, 7.56, 8.34, 9.12, 9.90, 10.68]
            + [grid(12.66 + 0.78 * k) for k in range(38)]  # 12.66 .. 41.52 (full 0.78 um uniform grid!)
        )

    def add_obs(self, net: str, layer: str, x1: float, y1: float, x2: float, y2: float) -> None:
        self.occ.setdefault(layer, []).append((net, min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)))

    def _free(self, net: str, layer: str, x1: float, y1: float, x2: float, y2: float, sp: float,
              allow_touch_pt: tuple[float, float] | None = None) -> bool:
        a1, b1, a2, b2 = min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)
        for onet, ox1, oy1, ox2, oy2 in self.occ.get(layer, []):
            if onet == net:
                if layer == "metal1":
                    continue
                if layer in ("metal2", "metal3", "metal4"):
                    # Same-net metal: allow true overlap/connection (dx==0 and dy==0),
                    # forbid near-miss notch (gap in (0.002, sp)) AND forbid narrow partial step-edge notches!
                    dx = max(0.0, max(a1 - ox2, ox1 - a2))
                    dy = max(0.0, max(b1 - oy2, oy1 - b2))
                    if (dx < sp - 1e-4 and dy < sp - 1e-4) and (dx > 0.002 or dy > 0.002):
                        return False
                    continue
                # via2 & via3: forbid close adjacent vias even on same net!
            if (a1 < ox2 + sp - 1e-4) and (a2 > ox1 - sp + 1e-4) and (b1 < oy2 + sp - 1e-4) and (b2 > oy1 - sp + 1e-4):
                return False
        return True

    def wire(self, net: str, layer: str, pts: list[tuple[float, float]], w: float) -> None:
        gpts = [(grid(x), grid(y)) for x, y in pts]
        self.c.wire(layer, gpts, w)
        for (x1, y1), (x2, y2) in zip(gpts, gpts[1:]):
            self.add_obs(net, layer, min(x1, x2) - w / 2, min(y1, y2) - w / 2,
                         max(x1, x2) + w / 2, max(y1, y2) + w / 2)

    def via1(self, net: str, x: float, y: float) -> tuple[float, float]:
        gx, gy = grid(x), grid(y)
        self.c.via1(gx, gy)
        self.add_obs(net, "metal1", gx - 0.16, gy - 0.16, gx + 0.16, gy + 0.16)
        self.add_obs(net, "metal2", gx - 0.16, gy - 0.16, gx + 0.16, gy + 0.16)
        return gx, gy

    def via2(self, net: str, x: float, y: float) -> tuple[float, float]:
        gx, gy = grid(x), grid(y)
        for onet, ox1, oy1, ox2, oy2 in self.occ.get("via2", []):
            if onet == net and abs(0.5*(ox1+ox2) - gx) < 0.01 and abs(0.5*(oy1+oy2) - gy) < 0.01:
                return gx, gy
        self.c.via2(gx, gy)
        self.add_obs(net, "metal2", gx - 0.20, gy - 0.20, gx + 0.20, gy + 0.20)
        self.add_obs(net, "metal3", gx - 0.20, gy - 0.20, gx + 0.20, gy + 0.20)
        self.add_obs(net, "via2",   gx - 0.14, gy - 0.14, gx + 0.14, gy + 0.14)
        return gx, gy

    def via3(self, net: str, x: float, y: float) -> tuple[float, float]:
        gx, gy = grid(x), grid(y)
        for onet, ox1, oy1, ox2, oy2 in self.occ.get("via3", []):
            if onet == net and abs(0.5*(ox1+ox2) - gx) < 0.01 and abs(0.5*(oy1+oy2) - gy) < 0.01:
                return gx, gy
        via3(self.c, gx, gy)
        self.add_obs(net, "metal3", gx - 0.26, gy - 0.26, gx + 0.26, gy + 0.26)
        self.add_obs(net, "metal4", gx - 0.26, gy - 0.26, gx + 0.26, gy + 0.26)
        self.add_obs(net, "via3", gx - 0.26, gy - 0.26, gx + 0.26, gy + 0.26)
        return gx, gy

    def li_to_m2(self, net: str, x: float, y: float) -> tuple[float, float]:
        gx, gy = grid(x), grid(y)
        self.c.pad("viali", gx, gy, 0.17)
        self.c.pad("metal1", gx, gy, 0.32, 0.26)
        self.c.pad("via1", gx, gy, 0.26)
        self.c.pad("metal2", gx, gy, 0.32)
        self.add_obs(net, "metal1", gx - 0.16, gy - 0.16, gx + 0.16, gy + 0.16)
        self.add_obs(net, "metal2", gx - 0.16, gy - 0.16, gx + 0.16, gy + 0.16)
        return gx, gy

    def strap_sd(self, net: str, xs: list[float], y: float, w: float = 0.32) -> tuple[float, float]:
        gy = grid(y)
        for sx in xs:
            self.via1(net, sx, gy)
        if len(xs) > 1:
            self.wire(net, "metal2", [(xs[0], gy), (xs[-1], gy)], w)
        return grid(0.5 * (xs[0] + xs[-1])), gy

    def find_free_m3(self, net: str, x1: float, x2: float, y_pref: float, y_min: float = 0.0, y_max: float = 42.5) -> float:
        cands = sorted([yt for yt in self.m3_tracks if y_min <= yt <= y_max], key=lambda yt: abs(yt - y_pref))
        for pad_x in (1.20, 0.60, 0.24):
            lo, hi = min(x1, x2) - pad_x, max(x1, x2) + pad_x
            for yt in cands:
                if self._free(net, "metal3", lo, yt - 0.20, hi, yt + 0.20, 0.31):
                    return yt
        raise RuntimeError(f"No free M3 track for net={net} x=[{x1:.2f},{x2:.2f}] near y={y_pref:.2f} in [{y_min},{y_max}]")

    def find_free_m2_x(self, net: str, x_pref: float, y1: float, y2: float, max_shift: float = 8.0, hw: float = 0.16) -> float:
        ylo, yhi = min(y1, y2) - 0.20, max(y1, y2) + 0.20
        step = 0.05
        nmax = int(round(max_shift / step))
        for k in range(nmax + 1):
            for sgn in ((0,) if k == 0 else (1, -1)):
                xc = grid(x_pref + sgn * k * step)
                if xc < -0.9 or xc > 60.1:
                    continue
                if (self._free(net, "metal2", xc - hw, ylo, xc + hw, yhi, 0.15)
                        and self._free(net, "metal2", xc - 0.20, y1 - 0.20, xc + 0.20, y1 + 0.20, 0.15)
                        and self._free(net, "metal2", xc - 0.20, y2 - 0.20, xc + 0.20, y2 + 0.20, 0.15)
                        and self._free(net, "via2", xc - 0.14, y1 - 0.14, xc + 0.14, y1 + 0.14, 0.14)
                        and self._free(net, "via2", xc - 0.14, y2 - 0.14, xc + 0.14, y2 + 0.14, 0.14)):
                    return xc
        raise RuntimeError(f"No free M2 lane for net={net} near x={x_pref:.2f} y=[{y1:.2f},{y2:.2f}]")

    def route_net_hv(self, net: str, pts: list[tuple[float, float]], y_pref: float,
                     y_min: float = 0.0, y_max: float = 42.5, force_y: float | None = None,
                     w2: float = 0.24, w3: float = 0.40) -> float:
        """Connect M2 anchor points via a conflict-free horizontal M3 trunk + conflict-free M2 drops.

        If a vertical M2 drop from (px, py) to (px, ym) hits an M2 obstacle, it automatically
        hops horizontally on a free local M3 stub (or short M2 dogleg) to a free M2 lane!
        """
        gpts = [(grid(px), grid(py)) for px, py in pts]
        xs_all = [p[0] for p in gpts]
        ym = grid(force_y) if force_y is not None else self.find_free_m3(net, min(xs_all), max(xs_all), y_pref, y_min, y_max)
        if force_y is not None:
            if not self._free(net, "metal3", min(xs_all) - 0.20, ym - 0.20, max(xs_all) + 0.20, ym + 0.20, 0.31):
                raise RuntimeError(f"Forced M3 y={ym} blocked for net={net} x=[{min(xs_all):.2f},{max(xs_all):.2f}]")

        trunk_xs: list[float] = []
        m2_start_idx = len(self.occ["metal2"])

        def m3_trunk_ok(x_cand: float, is_via3: bool = False) -> bool:
            lo_t = min(trunk_xs + [x_cand]) - 0.20
            hi_t = max(trunk_xs + [x_cand]) + 0.20
            if not self._free(net, "metal3", lo_t, ym - 0.20, hi_t, ym + 0.20, 0.31):
                return False
            if is_via3:
                return self._free(net, "metal3", x_cand - 0.26, ym - 0.26, x_cand + 0.26, ym + 0.26, 0.31)
            return True

        for px, py in gpts:
            # If a previously routed segment of THIS SAME NET already touches/covers this pin, solidify overlap and skip!
            already_conn = False
            for onet, ox1, oy1, ox2, oy2 in self.occ["metal2"][m2_start_idx:]:
                if onet != net:
                    continue
                if (px - 0.16 <= ox2 + 1e-4) and (px + 0.16 >= ox1 - 1e-4) and (py - 0.16 <= oy2 + 1e-4) and (py + 0.16 >= oy1 - 1e-4):
                    cx = max(ox1, min(ox2, px))
                    cy = max(oy1, min(oy2, py))
                    self.wire(net, "metal2", [(px, py), (cx, cy)], 0.32)
                    already_conn = True
                    break
            if already_conn:
                continue
            if abs(py - ym) < 1e-4:
                if -0.9 <= px <= 60.8 and abs(px - 0.35) > 0.01 and abs(px - 1.25) > 0.01:
                    if self._free(net, "metal2", px - 0.20, ym - 0.20, px + 0.20, ym + 0.20, 0.15) and self._free(net, "via2", px - 0.14, ym - 0.14, px + 0.14, ym + 0.14, 0.14) and m3_trunk_ok(px):
                        self.via2(net, px, ym)
                        trunk_xs.append(px)
                        continue
                else:
                    trunk_xs.append(px)
                    continue
            ylo, yhi = min(py, ym), max(py, ym)
            # Check direct vertical M2 drop at px
            if (self._free(net, "metal2", px - 0.12, ylo, px + 0.12, yhi, 0.155, allow_touch_pt=(px, py))
                    and self._free(net, "metal2", px - 0.20, ym - 0.20, px + 0.20, ym + 0.20, 0.15)
                    and m3_trunk_ok(px)
                    and self._free(net, "via2", px - 0.14, ym - 0.14, px + 0.14, ym + 0.14, 0.14)):
                self.wire(net, "metal2", [(px, py), (px, ym)], w2)
                self.via2(net, px, ym)
                trunk_xs.append(px)
            else:
                # Search BOTH directions (+x and -x) for a free M2 vertical lane xl whose horizontal M2 reach (px,yt)->(xl,yt) is ALSO free!
                found_m2 = False
                for dy_j in (0.0, 0.35, -0.35, 0.70, -0.70, 1.05, -1.05, -1.40, 1.40):
                    yt = grid(py + dy_j)
                    if yt < 0.30 or yt > 42.8:
                        continue
                    if dy_j != 0.0 and not self._free(net, "metal2", px - 0.12, min(py, yt), px + 0.12, max(py, yt), 0.155, allow_touch_pt=(px, py)):
                        continue
                    for k2 in range(1, 200):
                        for sgn2 in (1, -1):
                            xc = grid(px + sgn2 * k2 * 0.06)
                            if xc < -0.9 or xc > 58.5:
                                continue
                            if not self._free(net, "metal2", min(px, xc) - 0.12, yt - 0.12, max(px, xc) + 0.12, yt + 0.12, 0.155, allow_touch_pt=(px, py)):
                                continue
                            if (self._free(net, "metal2", xc - 0.12, min(yt, ym) - 0.12, xc + 0.12, max(yt, ym) + 0.12, 0.15)
                                    and self._free(net, "metal2", xc - 0.20, ym - 0.20, xc + 0.20, ym + 0.20, 0.15)
                                    and self._free(net, "via2", xc - 0.14, ym - 0.14, xc + 0.14, ym + 0.14, 0.14)
                                    and m3_trunk_ok(xc)):
                                path = [(px, py)]
                                if dy_j != 0.0:
                                    path.append((px, yt))
                                path.extend([(xc, yt), (xc, ym)])
                                self.wire(net, "metal2", path, w2)
                                # If final vertical leg to via2 is short (<0.56 um), widen to 0.40 to prevent same-net notch!
                                if abs(ym - yt) < 0.56 and self._free(net, "metal2", xc - 0.20, min(yt, ym) - 0.20, xc + 0.20, max(yt, ym) + 0.20, 0.15):
                                    self.wire(net, "metal2", [(xc, yt), (xc, ym)], 0.40)
                                self.via2(net, xc, ym)
                                trunk_xs.append(xc)
                                found_m2 = True
                                break
                        if found_m2:
                            break
                    if found_m2:
                        break
                if found_m2:
                    pass
                else:
                    try:
                        xl = self.find_free_m2_x(net, px, py, ym, max_shift=14.0)
                    except RuntimeError:
                        xl = None
                    # Hop on a local M3 stub near py, or M4 vertical jumper directly from (px, py) to (px, ym)!
                    # Check if M4 vertical jumper at px is free!
                    if (self._free(net, "metal2", px - 0.20, py - 0.20, px + 0.20, py + 0.20, 0.15)
                            and self._free(net, "metal4", px - 0.26, ylo - 0.26, px + 0.26, yhi + 0.26, 0.36)
                            and self._free(net, "metal3", px - 0.26, py - 0.26, px + 0.26, py + 0.26, 0.40)
                            and m3_trunk_ok(px, True)
                            and self._free(net, "via2", px - 0.14, py - 0.14, px + 0.14, py + 0.14, 0.16)
                            and self._free(net, "via2", px - 0.14, ym - 0.14, px + 0.14, ym + 0.14, 0.13)):
                        self.via2(net, px, py)
                        self.via3(net, px, py)
                        self.wire(net, "metal4", [(px, py), (px, ym)], 0.52)
                        self.via3(net, px, ym)
                        trunk_xs.append(px)
                    else:
                        # Shift via short free M3 track near py if M2 lane xl exists
                        if xl is not None:
                            ys = self.find_free_m3(net, min(px, xl), max(px, xl), py, max(0.0, py - 10.0), min(41.6, py + 10.0))
                        else:
                            ys = None
                        if ys is not None and self._free(net, "metal2", px - 0.12, min(py, ys), px + 0.12, max(py, ys), 0.155, allow_touch_pt=(px, py)) and self._free(net, "metal2", px - 0.20, ys - 0.20, px + 0.20, ys + 0.20, 0.155) and self._free(net, "metal2", xl - 0.20, ys - 0.20, xl + 0.20, ys + 0.20, 0.155) and m3_trunk_ok(xl):
                            self.wire(net, "metal2", [(px, py), (px, ys)], w2)
                            self.via2(net, px, ys)
                            self.wire(net, "metal3", [(px, ys), (xl, ys)], w3)
                            self.via2(net, xl, ys)
                            self.wire(net, "metal2", [(xl, ys), (xl, ym)], w2)
                            self.via2(net, xl, ym)
                            trunk_xs.append(xl)
                        else:
                            # Final fallback: try short M2 vertical move to a free y_mid, then M3/M4 hop
                            escaped = False
                            for dy_try in ((0.45, -0.45, 0.85, -0.85, 1.25, -1.25, -1.65, 1.65) if xl is not None else ()):
                                yt = grid(py + dy_try)
                                if yt < 0.35 or yt > 42.1:
                                    continue
                                if (self._free(net, "metal2", px - 0.12, min(py, yt), px + 0.12, max(py, yt), 0.155, allow_touch_pt=(px, py))
                                        and self._free(net, "metal2", min(px, xl) - 0.12, yt - 0.12, max(px, xl) + 0.12, yt + 0.12, 0.155) and m3_trunk_ok(xl)):
                                    self.wire(net, "metal2", [(px, py), (px, yt), (xl, yt), (xl, ym)], w2)
                                    self.via2(net, xl, ym)
                                    trunk_xs.append(xl)
                                    escaped = True
                                    break
                            if not escaped:
                                # Try finding a free M4 lane x4 near px (with horizontal M2/M3 hop or direct M4 at px)
                                for k4 in range(120):
                                    for sgn4 in ((0,) if k4 == 0 else (1, -1)):
                                        x4 = grid(px + sgn4 * k4 * 0.10)
                                        if x4 < 0.0 or x4 > 58.2:
                                            continue
                                        if not self._free(net, "metal4", x4 - 0.26, min(py, ym) - 0.26, x4 + 0.26, max(py, ym) + 0.26, 0.34):
                                            continue
                                        if not m3_trunk_ok(x4, True):
                                            continue
                                        # Connect (px, py) -> (x4, py) via free M2 or free M3
                                        if abs(x4 - px) < 1e-4 and self._free(net, "metal2", px - 0.20, py - 0.20, px + 0.20, py + 0.20, 0.15) and self._free(net, "via2", px - 0.14, py - 0.14, px + 0.14, py + 0.14, 0.14) and self._free(net, "metal3", px - 0.26, py - 0.26, px + 0.26, py + 0.26, 0.31):
                                            self.via2(net, px, py); self.via3(net, px, py)
                                            self.wire(net, "metal4", [(px, py), (px, ym)], 0.52)
                                            self.via3(net, px, ym)
                                            trunk_xs.append(px); escaped = True; break
                                        if self._free(net, "metal2", min(px, x4) - 0.12, py - 0.12, max(px, x4) + 0.12, py + 0.12, 0.155, allow_touch_pt=(px, py)) and self._free(net, "metal2", x4 - 0.20, py - 0.20, x4 + 0.20, py + 0.20, 0.15) and self._free(net, "via2", x4 - 0.14, py - 0.14, x4 + 0.14, py + 0.14, 0.14) and self._free(net, "metal3", x4 - 0.26, py - 0.26, x4 + 0.26, py + 0.26, 0.31):
                                            self.wire(net, "metal2", [(px, py), (x4, py)], w2)
                                            self.via2(net, x4, py); self.via3(net, x4, py)
                                            self.wire(net, "metal4", [(x4, py), (x4, ym)], 0.52)
                                            self.via3(net, x4, ym)
                                            trunk_xs.append(x4); escaped = True; break
                                    if escaped:
                                        break
                            if not escaped:
                                # Allow vertical M2 step +-0.5..1.5 then via2+via3+M4 to ym
                                # Step vertically on M2 to any free M3 landing yt4 (nearest py, incl. local +-0.25..0.75 um offsets) and ride a free M4 expressway to ym!
                                extra_ys = [grid(py + d) for d in (0.0, -0.25, 0.25, -0.45, 0.45, -0.65, 0.65, -0.85, 0.85) if 0.4 <= py + d <= 41.8]
                                cands_y4 = sorted(set(self.m3_tracks + extra_ys), key=lambda y: abs(y - py))
                                for yt4 in cands_y4:
                                    if not (self._free(net, "metal2", px - 0.12, min(py, yt4), px + 0.12, max(py, yt4), 0.155, allow_touch_pt=(px, py)) and self._free(net, "metal2", px - 0.20, yt4 - 0.20, px + 0.20, yt4 + 0.20, 0.15) and self._free(net, "via2", px - 0.14, yt4 - 0.14, px + 0.14, yt4 + 0.14, 0.14)):
                                        continue
                                    for k4b in range(60):
                                        for sgn4b in ((0,) if k4b == 0 else (1, -1)):
                                            x4b = grid(px + sgn4b * k4b * 0.20)
                                            if x4b < 0.0 or x4b > 58.0:
                                                continue
                                            if not self._free(net, "metal3", min(px, x4b) - 0.26, yt4 - 0.26, max(px, x4b) + 0.26, yt4 + 0.26, 0.31):
                                                continue
                                            if not self._free(net, "metal4", x4b - 0.26, min(yt4, ym) - 0.26, x4b + 0.26, max(yt4, ym) + 0.26, 0.34):
                                                continue
                                            if not m3_trunk_ok(x4b, True):
                                                continue
                                            if abs(yt4 - py) > 1e-4:
                                                self.wire(net, "metal2", [(px, py), (px, yt4)], w2)
                                            self.via2(net, px, yt4)
                                            if abs(x4b - px) > 1e-4:
                                                self.wire(net, "metal3", [(px, yt4), (x4b, yt4)], w3)
                                            self.via3(net, x4b, yt4)
                                            self.wire(net, "metal4", [(x4b, yt4), (x4b, ym)], 0.52)
                                            self.via3(net, x4b, ym)
                                            trunk_xs.append(x4b); escaped = True; break
                                        if escaped:
                                            break
                                    if escaped:
                                        break
                            if not escaped:
                                # Horizontal M2 step (px, py) -> (xh, py) -> M2 to yt4 -> M4 to ym!
                                for kh in range(1, 50):
                                    for sgnh in (1, -1):
                                        xh = grid(px + sgnh * kh * 0.08)
                                        if xh < 0.0 or xh > 58.0:
                                            continue
                                        if not self._free(net, "metal2", min(px, xh) - 0.12, py - 0.12, max(px, xh) + 0.12, py + 0.12, 0.155, allow_touch_pt=(px, py)):
                                            continue
                                        for yt4 in sorted(self.m3_tracks, key=lambda y: abs(y - py))[:14]:
                                            if not (self._free(net, "metal2", xh - 0.12, min(py, yt4), xh + 0.12, max(py, yt4), 0.15)
                                                    and self._free(net, "metal2", xh - 0.20, yt4 - 0.20, xh + 0.20, yt4 + 0.20, 0.15)
                                                    and self._free(net, "via2", xh - 0.14, yt4 - 0.14, xh + 0.14, yt4 + 0.14, 0.14)):
                                                continue
                                            for k4c in range(50):
                                                for sgn4c in ((0,) if k4c == 0 else (1, -1)):
                                                    x4c = grid(xh + sgn4c * k4c * 0.25)
                                                    if x4c < 0.0 or x4c > 58.0:
                                                        continue
                                                    if not self._free(net, "metal3", min(xh, x4c) - 0.26, yt4 - 0.26, max(xh, x4c) + 0.26, yt4 + 0.26, 0.31):
                                                        continue
                                                    if not self._free(net, "metal4", x4c - 0.26, min(yt4, ym) - 0.26, x4c + 0.26, max(yt4, ym) + 0.26, 0.34):
                                                        continue
                                                    if not m3_trunk_ok(x4c, True):
                                                        continue
                                                    self.wire(net, "metal2", [(px, py), (xh, py), (xh, yt4)], w2)
                                                    self.via2(net, xh, yt4)
                                                    if abs(x4c - xh) > 1e-4:
                                                        self.wire(net, "metal3", [(xh, yt4), (x4c, yt4)], w3)
                                                    self.via3(net, x4c, yt4)
                                                    self.wire(net, "metal4", [(x4c, yt4), (x4c, ym)], 0.52)
                                                    self.via3(net, x4c, ym)
                                                    trunk_xs.append(x4c); escaped = True; break
                                                if escaped:
                                                    break
                                            if escaped:
                                                break
                                        if escaped:
                                            break
                                    if escaped:
                                        break
                            if not escaped:
                                raise RuntimeError(f"Cannot escape pin ({px},{py}) cleanly for net={net} to ym={ym}")

        if len(trunk_xs) > 1 and max(trunk_xs) - min(trunk_xs) > 1e-4:
            self.wire(net, "metal3", [(min(trunk_xs), ym), (max(trunk_xs), ym)], w3)
        elif len(trunk_xs) == 1:
            # Ensure M3 min area >= 0.24 um^2 (pad 0.56 x 0.56)
            tx = trunk_xs[0]
            self.c.pad("metal3", tx, ym, 0.56, 0.50)
            self.add_obs(net, "metal3", tx - 0.28, ym - 0.25, tx + 0.28, ym + 0.25)
        return ym

    def check_all(self) -> list[str]:
        issues = []
        min_sp = {"metal2": 0.14, "metal3": 0.30, "metal4": 0.30}
        for lyr, sp in min_sp.items():
            rs = self.occ.get(lyr, [])
            for i in range(len(rs)):
                ni, x1i, y1i, x2i, y2i = rs[i]
                for j in range(i + 1, len(rs)):
                    nj, x1j, y1j, x2j, y2j = rs[j]
                    if ni == nj or ni.startswith("_obs") or nj.startswith("_obs"):
                        continue
                    dx = max(0.0, max(x1i - x2j, x1j - x2i))
                    dy = max(0.0, max(y1i - y2j, y1j - y2i))
                    if dx < sp - 1e-4 and dy < sp - 1e-4:
                        issues.append(f"{lyr} {ni} vs {nj} dx={dx:.3f} dy={dy:.3f}")
        return issues


def extract_sc_subckts(names: list[str]) -> str:
    txt = SC_SPICE.read_text()
    blocks = []
    for nm in names:
        full = f"sky130_fd_sc_hd__{nm}"
        m = re.search(rf"(^\.subckt\s+{re.escape(full)}\b.*?^\.ends\b[^\n]*)", txt, re.M | re.S)
        if not m:
            raise ValueError(f"Missing {full} in {SC_SPICE}")
        blocks.append(m[1])
    return "\n\n".join(blocks)


def make_flat_ref_spice(out_path: Path) -> None:
    sc_names = sorted(set(CELL_SITES.keys()) - {"tapvpwrvgnd_1"})
    sc_defs = extract_sc_subckts(sc_names)
    dut_txt = DUT_SPICE.read_text()
    # Expand serdes_* wrapper calls directly into SKY130 PDK models with exact W/L
    # so Netgen compares actual device W & L (not subckt default parameters).
    model_map = {
        "serdes_nfet":     "sky130_fd_pr__nfet_01v8",
        "serdes_pfet":     "sky130_fd_pr__pfet_01v8",
        "serdes_nfet_lvt": "sky130_fd_pr__nfet_01v8_lvt",
        "serdes_pfet_lvt": "sky130_fd_pr__pfet_01v8_lvt",
    }
    flat_lines = []
    for line in dut_txt.splitlines():
        m = re.match(r"^(\s*X\S+\s+\S+\s+\S+\s+\S+\s+\S+\s+)(serdes_(?:n|p)fet(?:_lvt)?)\b(.*)$", line)
        if m:
            prefix, wrap, rest = m.groups()
            mw = re.search(r"\bw=([0-9.eE+-]+)", rest)
            ml = re.search(r"\bl=([0-9.eE+-]+)", rest)
            w_val = mw.group(1) if mw else ("1.0" if "nfet" in wrap else "3.0")
            l_val = ml.group(1) if ml else "0.15"
            flat_lines.append(f"{prefix}{model_map[wrap]} l={l_val} w={w_val}")
        else:
            flat_lines.append(line)
    out_path.write_text(
        f"* LVS reference netlist for sspd_5g_pdk\n"
        f"{sc_defs}\n\n" + "\n".join(flat_lines) + "\n"
    )


def build_sspd_5g(out: Path) -> dict:
    cell = "sspd_5g_pdk"
    w = out / cell
    w.mkdir(parents=True, exist_ok=True)
    pwork = w / "_prims"
    pwork.mkdir(exist_ok=True)

    sc_lib = {nm: load_sc(nm) for nm in CELL_SITES}
    P = {
        "n_1_0p18_1":     clean_prim(pwork, "n_1_0p18_1",    "sky130_fd_pr__nfet_01v8",     dict(w=1.0,  l=0.18, nf=1,  conn_gates=1, guard=0)),
        "n_2_0p18_1":     clean_prim(pwork, "n_2_0p18_1",    "sky130_fd_pr__nfet_01v8",     dict(w=2.0,  l=0.18, nf=1,  conn_gates=1, guard=0)),
        "n_2_0p18_2":     clean_prim(pwork, "n_2_0p18_2",    "sky130_fd_pr__nfet_01v8",     dict(w=2.0,  l=0.18, nf=2,  conn_gates=1, guard=0)),
        "n_2_0p18_4":     clean_prim(pwork, "n_2_0p18_4",    "sky130_fd_pr__nfet_01v8",     dict(w=2.0,  l=0.18, nf=4,  conn_gates=1, guard=0)),
        "n_4_0p18_2":     clean_prim(pwork, "n_4_0p18_2",    "sky130_fd_pr__nfet_01v8",     dict(w=4.0,  l=0.18, nf=2,  conn_gates=1, guard=0)),
        "n_4_0p18_4":     clean_prim(pwork, "n_4_0p18_4",    "sky130_fd_pr__nfet_01v8",     dict(w=4.0,  l=0.18, nf=4,  conn_gates=1, guard=0)),
        "n_4_0p18_16":    clean_prim(pwork, "n_4_0p18_16",   "sky130_fd_pr__nfet_01v8",     dict(w=4.0,  l=0.18, nf=16, conn_gates=1, guard=0)),
        "n_4_0p50_10":    clean_prim(pwork, "n_4_0p50_10",   "sky130_fd_pr__nfet_01v8",     dict(w=4.0,  l=0.50, nf=10, conn_gates=1, guard=0)),
        "n_2_1p0_1":      clean_prim(pwork, "n_2_1p0_1",     "sky130_fd_pr__nfet_01v8",     dict(w=2.0,  l=1.00, nf=1,  conn_gates=1, guard=0)),
        "n_2_1p0_2":      clean_prim(pwork, "n_2_1p0_2",     "sky130_fd_pr__nfet_01v8",     dict(w=2.0,  l=1.00, nf=2,  conn_gates=1, guard=0)),
        "n_2_1p0_4":      clean_prim(pwork, "n_2_1p0_4",     "sky130_fd_pr__nfet_01v8",     dict(w=2.0,  l=1.00, nf=4,  conn_gates=1, guard=0)),
        "nl_0p6_0p50_1":  clean_prim(pwork, "nl_0p6_0p50_1", "sky130_fd_pr__nfet_01v8_lvt", dict(w=0.6,  l=0.50, nf=1,  conn_gates=1, guard=0)),
        "nl_0p6_0p15_1":  clean_prim(pwork, "nl_0p6_0p15_1", "sky130_fd_pr__nfet_01v8_lvt", dict(w=0.6,  l=0.15, nf=1,  conn_gates=1, guard=0)),
        "nl_1p5_0p15_1":  clean_prim(pwork, "nl_1p5_0p15_1", "sky130_fd_pr__nfet_01v8_lvt", dict(w=1.5,  l=0.15, nf=1,  conn_gates=1, guard=0)),
        "nl_1p5_0p15_2":  clean_prim(pwork, "nl_1p5_0p15_2", "sky130_fd_pr__nfet_01v8_lvt", dict(w=1.5,  l=0.15, nf=2,  conn_gates=1, guard=0)),
        "nl_2_0p15_2":    clean_prim(pwork, "nl_2_0p15_2",   "sky130_fd_pr__nfet_01v8_lvt", dict(w=2.0,  l=0.15, nf=2,  conn_gates=1, guard=0)),
        "nl_2p5_0p15_2":  clean_prim(pwork, "nl_2p5_0p15_2", "sky130_fd_pr__nfet_01v8_lvt", dict(w=2.5,  l=0.15, nf=2,  conn_gates=1, guard=0)),
        "nl_1_1p0_2":     clean_prim(pwork, "nl_1_1p0_2",    "sky130_fd_pr__nfet_01v8_lvt", dict(w=1.0,  l=1.00, nf=2,  conn_gates=1, guard=0)),
        "nl_2_1p0_2":     clean_prim(pwork, "nl_2_1p0_2",    "sky130_fd_pr__nfet_01v8_lvt", dict(w=2.0,  l=1.00, nf=2,  conn_gates=1, guard=0)),
        "p_2_0p18_1":     clean_prim(pwork, "p_2_0p18_1",    "sky130_fd_pr__pfet_01v8",     dict(w=2.0,  l=0.18, nf=1,  conn_gates=1, guard=0)),
        "p_2_0p18_2":     clean_prim(pwork, "p_2_0p18_2",    "sky130_fd_pr__pfet_01v8",     dict(w=2.0,  l=0.18, nf=2,  conn_gates=1, guard=0)),
        "p_1p5_0p50_1":   clean_prim(pwork, "p_1p5_0p50_1",  "sky130_fd_pr__pfet_01v8",     dict(w=1.5,  l=0.50, nf=1,  conn_gates=1, guard=0)),
        "p_2p4_0p15_1":   clean_prim(pwork, "p_2p4_0p15_1",  "sky130_fd_pr__pfet_01v8",     dict(w=2.4,  l=0.15, nf=1,  conn_gates=1, guard=0)),
        "p_3_0p15_1":     clean_prim(pwork, "p_3_0p15_1",    "sky130_fd_pr__pfet_01v8",     dict(w=3.0,  l=0.15, nf=1,  conn_gates=1, guard=0)),
        "p_3_0p15_2":     clean_prim(pwork, "p_3_0p15_2",    "sky130_fd_pr__pfet_01v8",     dict(w=3.0,  l=0.15, nf=2,  conn_gates=1, guard=0)),
        "p_3_0p15_4":     clean_prim(pwork, "p_3_0p15_4",    "sky130_fd_pr__pfet_01v8",     dict(w=3.0,  l=0.15, nf=4,  conn_gates=1, guard=0)),
        "p_4_0p15_4":     clean_prim(pwork, "p_4_0p15_4",    "sky130_fd_pr__pfet_01v8",     dict(w=4.0,  l=0.15, nf=4,  conn_gates=1, guard=0)),
        "p_2_0p60_2":     clean_prim(pwork, "p_2_0p60_2",    "sky130_fd_pr__pfet_01v8",     dict(w=2.0,  l=0.60, nf=2,  conn_gates=1, guard=0)),
        "p_2_0p60_4":     clean_prim(pwork, "p_2_0p60_4",    "sky130_fd_pr__pfet_01v8",     dict(w=2.0,  l=0.60, nf=4,  conn_gates=1, guard=0)),
    }
    mim52 = draw_mim(pwork, "mim52", 5.2, 5.2)
    mim56 = draw_mim(pwork, "mim56", 5.6, 5.6)

    c = Cell()
    rt = HVRouter(c)

    # =========================================================================
    # 1. BAND 0: Digital Standard Cells (2 flipped rows, y = 0 .. 5.44 um)
    # =========================================================================
    # Generous 2-tap spacing between adjacent logic cells guarantees >=0.46 um pin pitch!
    row0_spec = [
        ("t0_0", "tapvpwrvgnd_1"),
        ("Xctrl_ok", "and4_1"),
        ("t0_1", "tapvpwrvgnd_1"), ("t0_1b", "tapvpwrvgnd_1"),
        ("Xctrl_modeb", "inv_1"),
        ("t0_2", "tapvpwrvgnd_1"), ("t0_2b", "tapvpwrvgnd_1"),
        ("Xctrl_refb", "inv_2"),
        ("t0_3", "tapvpwrvgnd_1"), ("t0_3b", "tapvpwrvgnd_1"),
        ("Xctrl_ff1", "dfrtp_1"),
        ("t0_4", "tapvpwrvgnd_1"), ("t0_4b", "tapvpwrvgnd_1"),
        ("Xctrl_ff2", "dfrtp_1"),
        ("t0_5", "tapvpwrvgnd_1"), ("t0_5b", "tapvpwrvgnd_1"),
        ("Xctrl_act", "buf_4"),
        ("t0_6", "tapvpwrvgnd_1"), ("t0_6b", "tapvpwrvgnd_1"),
        ("Xctrl_cp", "inv_4"),
        ("t0_7", "tapvpwrvgnd_1"), ("t0_7b", "tapvpwrvgnd_1"),
        ("Xsmp_nand", "nand2_1"),
        ("t0_8", "tapvpwrvgnd_1"),
        ("Xsmp_inv0", "inv_1"),
        ("t0_9", "tapvpwrvgnd_1"), ("t0_9b", "tapvpwrvgnd_1"),
        ("Xsmp_i1", "inv_1"),
        ("t0_10", "tapvpwrvgnd_1"), ("t0_10b", "tapvpwrvgnd_1"),
        ("Xsmp_d1", "inv_2"),
        ("t0_11", "tapvpwrvgnd_1"),
        ("Xsmp_d2", "inv_4"),
        ("t0_12", "tapvpwrvgnd_1"), ("t0_12b", "tapvpwrvgnd_1"),
        ("Xsmpb_d1", "inv_2"),
        ("t0_13", "tapvpwrvgnd_1"),
        ("Xsmpb_d2", "inv_4"),
        ("t0_14", "tapvpwrvgnd_1"),
    ]
    n_sites = sum(CELL_SITES[k] for _, k in row0_spec)  # 117 sites = 53.82 um!

    row1_core = [
        ("t1_0", "tapvpwrvgnd_1"),
        ("Xpul_ds1", "dlygate4sd3_1"),
        ("t1_1", "tapvpwrvgnd_1"), ("t1_1b", "tapvpwrvgnd_1"),
        ("Xpul_ds2", "dlygate4sd1_1"),
        ("t1_2", "tapvpwrvgnd_1"), ("t1_2b", "tapvpwrvgnd_1"),
        ("Xpul_dw1", "dlygate4sd3_1"),
        ("t1_3", "tapvpwrvgnd_1"), ("t1_3b", "tapvpwrvgnd_1"),
        ("Xpul_dinv", "inv_1"),
        ("t1_4", "tapvpwrvgnd_1"), ("t1_4b", "tapvpwrvgnd_1"),
        ("Xpul_and", "and4_1"),
        ("t1_5", "tapvpwrvgnd_1"), ("t1_5b", "tapvpwrvgnd_1"),
        ("Xpul_i1", "inv_1"),
        ("t1_6", "tapvpwrvgnd_1"), ("t1_6b", "tapvpwrvgnd_1"),
        ("Xpul_d1", "inv_2"),
        ("t1_7", "tapvpwrvgnd_1"),
        ("Xpul_d2", "inv_4"),
        ("t1_8", "tapvpwrvgnd_1"), ("t1_8b", "tapvpwrvgnd_1"),
        ("Xpulb_d1", "inv_2"),
        ("t1_9", "tapvpwrvgnd_1"),
        ("Xpulb_d2", "inv_4"),
    ]
    n_core1 = sum(CELL_SITES[k] for _, k in row1_core)
    pad_l = (n_sites - n_core1) // 2
    pad_r = n_sites - n_core1 - pad_l
    row1_spec = [(f"t1_l{i}", "tapvpwrvgnd_1") for i in range(pad_l)] + row1_core + [(f"t1_r{i}", "tapvpwrvgnd_1") for i in range(pad_r)]

    x_sc_start = 1.00
    y_sc_top = grid(2 * ROW_H)  # 5.44
    sc_xy: dict[str, tuple[float, int, str]] = {}
    cur = x_sc_start
    for inst, kind in row0_spec:
        sc_xy[inst] = (grid(cur), 0, kind)
        c.include(sc_lib[kind], dx=grid(cur), dy=0.0, mirror_y=False)
        cur = grid(cur + CELL_SITES[kind] * SITE_W)
    x_sc_end = cur  # ~54.82 um
    cur = x_sc_start
    for inst, kind in row1_spec:
        sc_xy[inst] = (grid(cur), 1, kind)
        c.include(sc_lib[kind], dx=grid(cur), dy=y_sc_top, mirror_y=True)
        cur = grid(cur + CELL_SITES[kind] * SITE_W)

    def sc_pin(inst: str, pin: str) -> tuple[float, float]:
        x0, ridx, kind = sc_xy[inst]
        px, py = SC_PINS[kind][pin]
        return grid(x0 + px), grid(y_sc_top - py if ridx == 1 else py)

    # Digital power rails (M1)
    c.wire("metal1", [(x_sc_start, 0.0), (x_sc_end, 0.0)], 0.48)
    c.wire("metal1", [(x_sc_start, ROW_H), (x_sc_end, ROW_H)], 0.48)
    c.wire("metal1", [(x_sc_start, y_sc_top), (x_sc_end, y_sc_top)], 0.48)

    # =========================================================================
    # 2. ANALOG POWER FRAME & GUARD RINGS (62.0 x 52.8 um <= 65 x 55 um!)
    # =========================================================================
    x_gl = 0.00
    x_g12 = 23.20
    x_g23 = 40.00
    x_gr = 60.40
    x_in_port = -1.20
    x_out_port = 61.60

    y_vss = 11.60
    y_nwell_lo = 29.00
    y_vdd = 51.60

    c.rect("nwell", grid(x_gl - 0.65), y_nwell_lo, grid(x_gr + 0.65), grid(y_vdd + 0.65))

    draw_guard_strip_h(c, x_gl, x_gr, y_vss, False)
    draw_guard_strip_h(c, x_gl, x_gr, y_vdd, True)
    # Keep M2 open across y_vss=11.60 (M1 + M3 rail + 7 via_stack pillars) so vertical M2 signals cross freely!
    for mlyr, mw in (("metal1", 0.80), ("metal3", 0.90)):
        rt.wire("vss", mlyr, [(x_in_port, y_vss), (x_gr + 0.40, y_vss)], mw)
    for mlyr, mw in (("metal1", 0.80), ("metal2", 0.80), ("metal3", 0.90)):
        rt.wire("vdd", mlyr, [(x_gl - 0.40, y_vdd), (x_out_port, y_vdd)], mw)
    for xv in (x_gl, 11.60, x_g12, 31.60, x_g23, 49.30, x_gr):
        rt.via1("vss", xv, y_vss); rt.via2("vss", xv, y_vss)
        rt.via1("vdd", xv, y_vdd); rt.via2("vdd", xv, y_vdd)

    for xg in (x_gl, x_g12, x_g23, x_gr):
        draw_guard_wall_v(c, xg, y_vss, 28.00, False)
        draw_guard_wall_v(c, xg, 29.80, y_vdd, True)

    # Tie Digital VGND (y=0, 5.44) -> Analog VSS (y=11.60) on left M2 trunk x=-0.60
    x_vss_trk = -0.60
    for yv in (0.0, y_sc_top):
        rt.via1("vss", x_sc_start + 0.16, yv)
        rt.wire("vss", "metal2", [(x_vss_trk, yv), (x_sc_start + 0.16, yv)], 0.48)
    rt.wire("vss", "metal2", [(x_vss_trk, 0.0), (x_vss_trk, y_vss)], 0.44)
    rt.via2("vss", x_vss_trk, y_vss)

    # Tie Digital VPWR (y=2.72) -> Analog VDD (y=51.60) via right M4 trunk at x=58.60!
    rt.via1("vdd", x_sc_end - 0.16, ROW_H)
    rt.wire("vdd", "metal2", [(x_sc_end - 0.16, ROW_H), (x_gr, ROW_H)], 0.48)
    rt.wire("vdd", "metal2", [(x_gr, ROW_H), (x_gr, 9.80)], 0.48)
    rt.via2("vdd", x_gr, 9.80)
    rt.via3("vdd", x_gr, 9.80)
    rt.via3("vdd", x_gr, y_vdd)
    rt.wire("vdd", "metal4", [(x_gr, 9.80), (x_gr, y_vdd)], 0.70)

    # =========================================================================
    # 3. PLACE ALL ANALOG TRANSISTORS & TOP MIM BAY (y_mim = 46.60)
    # =========================================================================
    D: dict[str, dict] = {}

    def place(inst: str, pname: str, dx: float, dy: float, is_pmos: bool, mirror_y: bool = False) -> dict:
        prim = P[pname]
        gdx, gdy = grid(dx), grid(dy)
        c.include(prim, dx=gdx, dy=gdy, mirror_y=mirror_y)
        info = prim_info(prim, gdx, gdy, is_pmos, mirror_y=mirror_y)
        D[inst] = info
        return info

    # --- COLUMN 1 (x = 0.8 .. 22.4): Symmetric sspd_clk_buf ---
    place("Xtp_en",   "n_4_0p18_16",    5.80, 15.00, False)
    place("Xtn_en",   "n_4_0p18_16",   17.40, 15.00, False)
    place("Xacn_off", "n_2_0p18_2",    11.60, 15.00, False)
    place("Xtp",      "n_4_0p50_10",    5.80, 20.60, False)
    place("Xtn",      "n_4_0p50_10",   17.40, 20.60, False)
    # Row N3 (dy=25.40 -> y_max=27.09 < 29.00 NWELL)
    place("Xp1",      "nl_2p5_0p15_2",  1.80, 25.40, False)
    place("Xp2",      "nl_2p5_0p15_2",  3.80, 25.40, False)
    place("Xrfp_n",   "nl_0p6_0p50_1",  5.70, 25.40, False)
    place("Xi1p_n",   "nl_2_0p15_2",    7.40, 25.40, False)
    place("Xk1p_n",   "nl_0p6_0p15_1",  9.00, 25.40, False)
    place("Xi2p_n",   "nl_2_0p15_2",   10.60, 25.40, False)
    place("Xi2n_n",   "nl_2_0p15_2",   12.60, 25.40, False)
    place("Xk1n_n",   "nl_0p6_0p15_1", 14.20, 25.40, False)
    place("Xi1n_n",   "nl_2_0p15_2",   15.80, 25.40, False)
    place("Xrfn_n",   "nl_0p6_0p50_1", 17.50, 25.40, False)
    place("Xn2",      "nl_2p5_0p15_2", 19.40, 25.40, False)
    place("Xn1",      "nl_2p5_0p15_2", 21.40, 25.40, False)
    # Col 1 PMOS Row P1 (dy=34.20, mirror_y=True -> gates face down at ~32.4!)
    place("Xlp1",     "p_3_0p15_4",     2.20, 34.20, True, mirror_y=True)
    place("Xlp2",     "p_3_0p15_4",     5.40, 34.20, True, mirror_y=True)
    place("Xi1p_p",   "p_4_0p15_4",     8.60, 34.20, True, mirror_y=True)
    place("Xi1n_p",   "p_4_0p15_4",    14.60, 34.20, True, mirror_y=True)
    place("Xln2",     "p_3_0p15_4",    17.80, 34.20, True, mirror_y=True)
    place("Xln1",     "p_3_0p15_4",    21.00, 34.20, True, mirror_y=True)
    # Col 1 PMOS Row P2 (dy=39.80 -> y=37.30..42.30)
    place("Xrfp_p",   "p_1p5_0p50_1",   2.20, 39.80, True, mirror_y=True)
    place("Xacp_off", "p_2_0p18_2",     4.60, 39.80, True, mirror_y=True)
    place("Xk1p_p",   "p_2p4_0p15_1",   7.00, 39.80, True, mirror_y=True)
    place("Xi2p_p",   "p_4_0p15_4",     9.80, 39.80, True, mirror_y=True)
    place("Xi2n_p",   "p_4_0p15_4",    13.40, 39.80, True, mirror_y=True)
    place("Xk1n_p",   "p_2p4_0p15_1",  16.20, 39.80, True, mirror_y=True)
    place("Xrfn_p",   "p_1p5_0p50_1",  18.80, 39.80, True, mirror_y=True)

    # --- COLUMN 2 (x = 24.0 .. 39.2): Symmetric sspd_sampler + Equalizers ---
    place("Xsmp_eq_n", "n_1_0p18_1",   26.50, 14.00, False)
    place("Xpul_eq_n", "n_1_0p18_1",   36.70, 14.00, False)
    place("Xswp_n",   "nl_1p5_0p15_2", 25.40, 25.40, False)
    place("Xdmp_n",   "nl_1p5_0p15_1", 28.20, 25.40, False)
    place("Xdmn_n",   "nl_1p5_0p15_1", 35.00, 25.40, False)
    place("Xswn_n",   "nl_1p5_0p15_2", 37.80, 25.40, False)
    place("Xswp_p",   "p_3_0p15_2",    25.40, 34.20, True, mirror_y=True)
    place("Xdmp_p",   "p_3_0p15_1",    28.20, 34.20, True, mirror_y=True)
    place("Xdmn_p",   "p_3_0p15_1",    35.00, 34.20, True, mirror_y=True)
    place("Xswn_p",   "p_3_0p15_2",    37.80, 34.20, True, mirror_y=True)
    place("Xsmp_eq_p", "p_2_0p18_1",   26.50, 39.80, True, mirror_y=True)
    place("Xpul_eq_p", "p_2_0p18_1",   36.70, 39.80, True, mirror_y=True)

    # --- COLUMN 3 (x = 40.8 .. 59.6): Bias + 20 uA 5T SSCP + T-Gate Steering + Dummy Servo ---
    place("Xot_en",    "n_2_0p18_4",   45.20, 14.40, False)
    place("Xdt_en",    "n_4_0p18_2",   52.40, 15.00, False)
    place("Xbd",       "n_2_1p0_1",    41.40, 20.00, False)
    place("Xot",       "n_2_1p0_2",    45.80, 20.00, False)
    place("Xdt",       "n_2_1p0_2",    50.80, 20.00, False)
    place("Xtg_out_n", "n_2_0p18_1",   54.00, 20.00, False)
    place("Xtg_dm_n",  "n_1_0p18_1",   56.00, 20.00, False)
    place("Xtg_dum_n", "n_2_0p18_1",   58.00, 20.00, False)
    place("Xsa",       "nl_1_1p0_2",   42.60, 25.40, False)
    place("Xsb",       "nl_1_1p0_2",   46.80, 25.40, False)
    place("Xda",       "nl_1_1p0_2",   51.40, 25.40, False)
    place("Xdb",       "nl_1_1p0_2",   55.60, 25.40, False)
    place("Xsla",      "p_2_0p60_2",   43.00, 34.20, True, mirror_y=True)
    place("Xslb",      "p_2_0p60_2",   47.60, 34.20, True, mirror_y=True)
    place("Xdla",      "p_2_0p60_4",   52.20, 34.20, True, mirror_y=True)
    place("Xdlb",      "p_2_0p60_4",   56.80, 34.20, True, mirror_y=True)
    place("Xtg_out_p", "p_2_0p18_2",   43.00, 39.80, True, mirror_y=True)
    place("Xtg_dm_p",  "p_2_0p18_1",   46.00, 39.80, True, mirror_y=True)
    place("Xtg_dum_p", "p_2_0p18_2",   49.00, 39.80, True, mirror_y=True)

    # --- DEDICATED TOP MIM CAPACITOR BAY (y_mim = 46.60 -> y=[43.6..49.6], >1.5 um from ALL M3!) ---
    # All 5 MIM caps separated by >= 1.60 um (> 1.34 um capm.11 rule!)
    y_mim = 46.60
    mim_pos = {
        "Xcac_p": (5.20,  y_mim, mim52, 3.27, -0.73),
        "Xcac_n": (17.30, y_mim, mim52, 3.27, -0.73),
        "Xcsp":   (27.20, y_mim, mim52, 3.27, -0.73),
        "Xcsn":   (36.00, y_mim, mim52, 3.27, -0.73),
        "Xcdum":  (55.00, y_mim, mim56, 3.47, -0.73),
    }
    for mname, (mx, my, mcell, _, _) in mim_pos.items():
        c.include(mcell, dx=mx, dy=my)
        bx = mcell.bbox()
        # Register M3 + M4 keepouts around each MIM cap (1.40 um margin on M3 for capm.11!)
        rt.add_obs(f"_obs_mim_{mname}", "metal3", mx + bx[0] - 1.15, my + bx[1] - 1.15, mx + bx[2] + 1.15, my + bx[3] + 1.15)
        rt.add_obs(f"_obs_mim_{mname}", "metal4", mx + bx[0], my + bx[1], mx + bx[2], my + bx[3])

    # =========================================================================
    # 4. SAFE TERMINAL TAP HELPERS (Zero M1 spacing violation on any W/L!)
    # =========================================================================
    def tap_sd(net: str, inst: str, which: str) -> tuple[float, float]:
        """Safely tap 'S' (even sds), 'D' (odd sds), or 'SD' (shorted dummy) to M2.

        Staggers S/D vertically on 1-finger devices and stays >= 0.22 um clear of gate M1 bar.
        """
        info = D[inst]
        sds = info["sds"]
        dy = info["dy"]
        h = info["y_max"] - info["y_min"]
        mir = info["mirror_y"]  # False = NMOS (gate at TOP), True = PMOS (gate at BOTTOM)

        if which == "SD":
            # Dummy transistor: solid M1 bar across all S/D fingers at center y=dy, ONE via1!
            c.rect("metal1", sds[0] - 0.11, dy - 0.16, sds[-1] + 0.11, dy + 0.16)
            xc = grid(0.5 * (sds[0] + sds[-1]))
            return rt.via1(net, xc, dy)

        xs = sds[::2] if which == "S" else sds[1::2]
        # Guarantee |y_S - y_D| >= 0.56 um AND >= 0.22 um clear of gate M1 bar on EVERY transistor!
        if h >= 2.40:
            yt = grid(dy - 0.54 if which == "S" else dy + 0.45) if not mir else grid(dy + 0.54 if which == "S" else dy - 0.45)
        elif h >= 1.70:
            yt = grid(dy - 0.42 if which == "S" else dy + 0.22) if not mir else grid(dy + 0.42 if which == "S" else dy - 0.22)
        else:
            # For W <= 1.5 um: extend S M1 cleanly outside open side (botc=0!) -> zero M1/M2 crowding with D or Gate!
            if which == "S":
                y_ext = grid(info["y_min"] - 0.38) if not mir else grid(info["y_max"] + 0.38)
                for sx in xs:
                    c.rect("metal1", grid(sx - 0.115), min(dy, y_ext) - 0.12, grid(sx + 0.115), max(dy, y_ext) + 0.12)
                yt = y_ext
            else:
                # For tiny W=0.6 (h<=0.80), shift D 0.06 um away from gate M1 bar -> >= 0.22 um met1.2 clearance!
                d_off = -0.06 if h <= 0.85 else 0.04
                yt = grid(dy + d_off if not mir else dy - d_off)
        return rt.strap_sd(net, xs, yt, 0.32)

    def tap_g(net: str, inst: str) -> tuple[float, float]:
        gx, gy = D[inst]["g_pts"][0]
        mir = D[inst]["mirror_y"]
        # Shift via1 0.065 um outward onto gate M1 bar away from S/D M1 fingers -> >= 0.18 um met1.2 clearance!
        gy_safe = grid(gy - 0.065 if mir else gy + 0.065)
        return rt.via1(net, gx, gy_safe)

    # =========================================================================
    # 5A. PRE-TAP ALL ANALOG & DIGITAL TERMINALS FIRST (zero blind M2 shorts!)
    # =========================================================================
    def p2(net: str, inst: str, pin: str) -> tuple[float, float]:
        px, py = sc_pin(inst, pin)
        return rt.li_to_m2(net, px, py)

    def sc_m1_link(net: str, i1: str, p1: str, i2: str, p2_name: str) -> None:
        a = sc_pin(i1, p1)
        b = sc_pin(i2, p2_name)
        for pt in (a, b):
            c.pad("viali", pt[0], pt[1], 0.17)
            c.pad("metal1", pt[0], pt[1], 0.30)
        if abs(a[1] - b[1]) < 1e-4:
            c.wire("metal1", [a, b], 0.24)
        else:
            xm = grid(0.5 * (a[0] + b[0]))
            c.wire("metal1", [a, (xm, a[1]), (xm, b[1]), b], 0.24)

    sc_m1_link("smp_b1",    "Xsmp_d1",   "Y", "Xsmp_d2",   "A")
    sc_m1_link("smpb_b1",   "Xsmpb_d1",  "Y", "Xsmpb_d2",  "A")
    sc_m1_link("ref_ds",    "Xpul_ds1",  "X", "Xpul_ds2",  "A")
    sc_m1_link("ref_d2",    "Xpul_dw1",  "X", "Xpul_dinv", "A")
    sc_m1_link("pul_b1",    "Xpul_d1",   "Y", "Xpul_d2",   "A")
    sc_m1_link("pulb_b1",   "Xpulb_d1",  "Y", "Xpulb_d2",  "A")
    sc_m1_link("smp_pre",   "Xsmp_inv0", "Y", "Xsmp_i1",   "A")
    sc_m1_link("pul_pre",   "Xpul_and",  "X", "Xpul_i1",   "A")

    # Pre-drop M4 from MIM top plates C1 to y=41.52 (Xcac_n shifted +0.10 um -> 0.23 um clear of Row P2 vdd!)
    mim_c1_pts = {}
    for mnm, net in (("Xcac_p", "ap_ac"), ("Xcac_n", "an_ac"), ("Xcsp", "vsp"), ("Xcsn", "vsn"), ("Xcdum", "dum")):
        mx, my, _, _, c1x = mim_pos[mnm]
        cx = grid(mx + c1x)
        rt.wire(net, "metal4", [(cx, my), (cx, 41.52)], 0.52)
        rt.via3(net, cx, 41.52)
        rt.via2(net, cx, 41.52)
        mim_c1_pts[mnm] = (cx, 41.52)

    # Pre-tap ALL power terminals FIRST (only the local S/G via1 pads, NO long wires yet!)
    n1_vss_pts  = [tap_sd("vss", nm, "S") for nm in ("Xtp_en", "Xtn_en", "Xacn_off", "Xot_en", "Xdt_en", "Xbd")]
    n3_vss_pts  = [tap_sd("vss", nm, "S") for nm in ("Xi1p_n", "Xk1p_n", "Xi2p_n", "Xi2n_n", "Xk1n_n", "Xi1n_n")]
    eq_vss_pts  = [tap_g("vss", nm) for nm in ("Xsmp_eq_p", "Xpul_eq_p")]
    eq_vdd_pts  = [tap_g("vdd", nm) for nm in ("Xsmp_eq_n", "Xpul_eq_n")]
    p2_vdd_pts  = [tap_sd("vdd", nm, "S") for nm in ("Xacp_off", "Xk1p_p", "Xi2p_p", "Xi2n_p", "Xk1n_p")]
    p1_vdd_pts  = [tap_sd("vdd", nm, "S") for nm in ("Xlp1", "Xlp2", "Xi1p_p", "Xi1n_p", "Xln2", "Xln1", "Xsla", "Xslb", "Xdla", "Xdlb")]

    # Pre-tap ALL tail links
    tail_links = [
        ("tp_s",   tap_sd("tp_s",   "Xtp_en", "D"), tap_sd("tp_s",   "Xtp", "S")),
        ("tn_s",   tap_sd("tn_s",   "Xtn_en", "D"), tap_sd("tn_s",   "Xtn", "S")),
        ("ota_ts", tap_sd("ota_ts", "Xot_en", "D"), tap_sd("ota_ts", "Xot", "S")),
        ("dum_ts", tap_sd("dum_ts", "Xdt_en", "D"), tap_sd("dum_ts", "Xdt", "S")),
    ]

    # Pre-tap ALL signal nets (registers EVERY M1/M2 pad before a single long wire is drawn!)
    # sspd_mode_en & mode_b use dedicated M4 vertical trunks at x=0.35 and x=1.15 -> ZERO M2 conflict!
    x_mode_m4 = 0.35
    x_modb_m4 = 1.25
    net_specs = [
        ("rst_b",        [(x_in_port, 0.40), p2("rst_b", "Xctrl_ok", "D")], 0.40, 0.0, 5.5, 0.40),
        ("ref",          [(x_in_port, 1.96), p2("ref", "Xctrl_refb", "A"), p2("ref", "Xpul_ds1", "A")], 1.96, 0.0, 5.5, 1.96),
        ("lock_det",     [(x_in_port, 3.52), p2("lock_det", "Xctrl_ok", "B")], 3.52, 0.0, 5.5, 3.52),
        ("vctrl_ok",     [(x_in_port, 5.08), p2("vctrl_ok", "Xctrl_ok", "C")], 5.08, 0.0, 5.5, 5.08),
        ("lock_ok",      [p2("lock_ok", "Xctrl_ok", "X"), p2("lock_ok", "Xctrl_ff1", "D"), p2("lock_ok", "Xctrl_ff1", "RESET_B"), p2("lock_ok", "Xctrl_ff2", "RESET_B")], 2.74, 0.0, 5.5, None),
        ("ref_b",        [p2("ref_b", "Xctrl_refb", "Y"), p2("ref_b", "Xctrl_ff1", "CLK"), p2("ref_b", "Xctrl_ff2", "CLK"), p2("ref_b", "Xsmp_nand", "A")], 0.40, 0.0, 5.5, None),
        ("q1",           [p2("q1", "Xctrl_ff1", "Q"), p2("q1", "Xctrl_ff2", "D")], 1.18, 0.0, 5.5, None),
        ("q2",           [p2("q2", "Xctrl_ff2", "Q"), p2("q2", "Xctrl_act", "A"), p2("q2", "Xctrl_cp", "A")], 1.18, 0.0, 5.5, None),
        ("cp_active",    [p2("cp_active", "Xctrl_cp", "Y"), (x_out_port, 1.18)], 1.18, 0.0, 5.5, 1.18),
        ("ref_d1",       [p2("ref_d1", "Xpul_ds2", "X"), p2("ref_d1", "Xpul_dw1", "A"), p2("ref_d1", "Xpul_and", "B")], 5.08, 0.0, 5.5, None),
        ("ref_d2b",      [p2("ref_d2b", "Xpul_dinv", "Y"), p2("ref_d2b", "Xpul_and", "C")], 3.52, 0.0, 5.5, None),
        ("smp_pre_b",    [p2("smp_pre_b", "Xsmp_nand", "Y"), p2("smp_pre_b", "Xsmp_inv0", "A")], 1.18, 0.0, 5.5, None),
        ("smp_c",        [p2("smp_c", "Xsmp_i1", "Y"), p2("smp_c", "Xsmpb_d1", "A")], 2.74, 0.0, 5.5, None),
        ("pul_c",        [p2("pul_c", "Xpul_i1", "Y"), p2("pul_c", "Xpulb_d1", "A")], 3.52, 0.0, 5.5, None),
        ("sspd_active",  [p2("sspd_active", "Xctrl_act", "X"), p2("sspd_active", "Xsmp_nand", "B"), p2("sspd_active", "Xpul_and", "A"), p2("sspd_active", "Xpul_and", "D"), (x_out_port, 7.56)], 7.56, 5.8, 10.8, 7.56),
        ("sspd_mode_en", [(x_in_port, 6.00), p2("sspd_mode_en", "Xctrl_ok", "A"), p2("sspd_mode_en", "Xctrl_modeb", "A"), (x_mode_m4, 6.00)], 6.00, 5.8, 10.8, 6.00),
        ("sspd_mode_en", [(x_mode_m4, 17.34), tap_g("sspd_mode_en", "Xtp_en"), tap_g("sspd_mode_en", "Xtn_en"), tap_g("sspd_mode_en", "Xdt_en")], 17.34, 12.6, 41.6, 17.34),
        ("sspd_mode_en", [(x_mode_m4, 36.06), tap_g("sspd_mode_en", "Xrfp_n"), tap_g("sspd_mode_en", "Xrfn_n"), tap_g("sspd_mode_en", "Xacp_off")], 36.06, 12.6, 41.6, 36.06),
        ("mode_b",       [p2("mode_b", "Xctrl_modeb", "Y"), (x_modb_m4, 6.78)], 6.78, 5.8, 10.8, 6.78),
        ("mode_b",       [(x_modb_m4, 18.12), tap_g("mode_b", "Xacn_off")], 18.12, 12.6, 41.6, 18.12),
        ("mode_b",       [(x_modb_m4, 37.62), tap_g("mode_b", "Xrfp_p"), tap_g("mode_b", "Xrfn_p")], 37.62, 12.6, 41.6, 37.62),
        ("smp_pre",      [p2("smp_pre", "Xsmp_inv0", "Y"), tap_sd("smp_pre", "Xsmp_eq_n", "S"), tap_sd("smp_pre", "Xsmp_eq_p", "S")], 8.34, 5.8, 10.8, None),
        ("smp_t",        [p2("smp_t", "Xsmp_d1", "A"), tap_sd("smp_t", "Xsmp_eq_n", "D"), tap_sd("smp_t", "Xsmp_eq_p", "D")], 9.12, 5.8, 10.8, None),
        ("pul_pre",      [p2("pul_pre", "Xpul_and", "X"), tap_sd("pul_pre", "Xpul_eq_n", "S"), tap_sd("pul_pre", "Xpul_eq_p", "S")], 9.90, 5.8, 10.8, None),
        ("pul_t",        [p2("pul_t", "Xpul_d1", "A"), tap_sd("pul_t", "Xpul_eq_n", "D"), tap_sd("pul_t", "Xpul_eq_p", "D")], 10.68, 5.8, 10.8, None),
        ("ibias",        [tap_sd("ibias", "Xbd", "D"), (x_out_port, 22.80)] + [tap_g("ibias", nm) for nm in ("Xbd", "Xtp", "Xtn", "Xot", "Xdt")], 22.80, 12.6, 41.6, 22.80),
        ("tp",           [tap_sd("tp", "Xtp", "D"), tap_sd("tp", "Xp1", "S"), tap_sd("tp", "Xp2", "S")], 23.58, 12.6, 41.6, None),
        ("tn",           [tap_sd("tn", "Xtn", "D"), tap_sd("tn", "Xn1", "S"), tap_sd("tn", "Xn2", "S")], 23.58, 12.6, 41.6, None),
        ("clkp",         [(x_in_port, 27.48), tap_g("clkp", "Xp1"), tap_g("clkp", "Xn2")], 27.48, 12.6, 41.6, 27.48),
        ("clkn",         [(x_in_port, 28.26), tap_g("clkn", "Xp2"), tap_g("clkn", "Xn1")], 28.26, 12.6, 41.6, 28.26),
        ("dp",           [tap_sd("dp", "Xp1", "D"), tap_sd("dp", "Xlp1", "D"), tap_g("dp", "Xlp1"), tap_g("dp", "Xlp2")], 29.04, 12.6, 41.6, None),
        ("dn",           [tap_sd("dn", "Xn1", "D"), tap_sd("dn", "Xln1", "D"), tap_g("dn", "Xln1"), tap_g("dn", "Xln2")], 29.04, 12.6, 41.6, None),
        ("ap_ac",        [mim_c1_pts["Xcac_p"], tap_sd("ap_ac", "Xrfp_n", "S"), tap_sd("ap_ac", "Xrfp_p", "S"), tap_sd("ap_ac", "Xacp_off", "D"), tap_g("ap_ac", "Xi1p_n"), tap_g("ap_ac", "Xi1p_p")], 30.60, 12.6, 41.6, None),
        ("an_ac",        [mim_c1_pts["Xcac_n"], tap_sd("an_ac", "Xrfn_n", "S"), tap_sd("an_ac", "Xrfn_p", "S"), tap_sd("an_ac", "Xacn_off", "D"), tap_g("an_ac", "Xi1n_n"), tap_g("an_ac", "Xi1n_p")], 30.60, 12.6, 41.6, None),
        ("m1p",          [tap_sd("m1p", "Xi1p_n", "D"), tap_sd("m1p", "Xi1p_p", "D"), tap_sd("m1p", "Xrfp_n", "D"), tap_sd("m1p", "Xrfp_p", "D"), tap_sd("m1p", "Xk1p_n", "D"), tap_sd("m1p", "Xk1p_p", "D"), tap_g("m1p", "Xk1n_n"), tap_g("m1p", "Xk1n_p"), tap_g("m1p", "Xi2p_n"), tap_g("m1p", "Xi2p_p")], 31.38, 12.6, 41.6, None),
        ("m1n",          [tap_sd("m1n", "Xi1n_n", "D"), tap_sd("m1n", "Xi1n_p", "D"), tap_sd("m1n", "Xrfn_n", "D"), tap_sd("m1n", "Xrfn_p", "D"), tap_sd("m1n", "Xk1n_n", "D"), tap_sd("m1n", "Xk1n_p", "D"), tap_g("m1n", "Xk1p_n"), tap_g("m1n", "Xk1p_p"), tap_g("m1n", "Xi2n_n"), tap_g("m1n", "Xi2n_p")], 32.16, 12.6, 41.6, None),
        ("smp",          [p2("smp", "Xsmp_d2", "Y"), tap_g("smp", "Xswp_n"), tap_g("smp", "Xswn_n"), tap_g("smp", "Xdmp_p"), tap_g("smp", "Xdmn_p")], 29.04, 12.6, 41.6, None),
        ("smp_b",        [p2("smp_b", "Xsmpb_d2", "Y"), tap_g("smp_b", "Xswp_p"), tap_g("smp_b", "Xswn_p"), tap_g("smp_b", "Xdmp_n"), tap_g("smp_b", "Xdmn_n"), tap_g("smp_b", "Xot_en")], 29.82, 12.6, 41.6, None),
        ("vsp",          [mim_c1_pts["Xcsp"], tap_sd("vsp", "Xswp_n", "D"), tap_sd("vsp", "Xswp_p", "D"), tap_sd("vsp", "Xdmp_n", "SD"), tap_sd("vsp", "Xdmp_p", "SD"), tap_g("vsp", "Xsb")], 27.48, 12.6, 41.6, None),
        ("vsn",          [mim_c1_pts["Xcsn"], tap_sd("vsn", "Xswn_n", "D"), tap_sd("vsn", "Xswn_p", "D"), tap_sd("vsn", "Xdmn_n", "SD"), tap_sd("vsn", "Xdmn_p", "SD"), tap_g("vsn", "Xsa")], 28.26, 12.6, 41.6, None),
        ("bufp",         [tap_sd("bufp", "Xi2p_n", "D"), tap_sd("bufp", "Xi2p_p", "D"), tap_sd("bufp", "Xswp_n", "S"), tap_sd("bufp", "Xswp_p", "S")], 39.18, 12.6, 41.6, None),
        ("bufn",         [tap_sd("bufn", "Xi2n_n", "D"), tap_sd("bufn", "Xi2n_p", "D"), tap_sd("bufn", "Xswn_n", "S"), tap_sd("bufn", "Xswn_p", "S")], 39.96, 12.6, 41.6, None),
        ("ota_t",        [tap_sd("ota_t", "Xot", "D"), tap_sd("ota_t", "Xsa", "S"), tap_sd("ota_t", "Xsb", "S")], 23.58, 12.6, 41.6, None),
        ("dum_t",        [tap_sd("dum_t", "Xdt", "D"), tap_sd("dum_t", "Xda", "S"), tap_sd("dum_t", "Xdb", "S")], 23.58, 12.6, 41.6, None),
        ("sda",          [tap_sd("sda", "Xsa", "D"), tap_sd("sda", "Xsla", "D"), tap_g("sda", "Xsla"), tap_g("sda", "Xslb")], 29.04, 12.6, 41.6, None),
        ("dda",          [tap_sd("dda", "Xda", "D"), tap_sd("dda", "Xdla", "D"), tap_g("dda", "Xdla"), tap_g("dda", "Xdlb")], 29.04, 12.6, 41.6, None),
        ("pul",          [p2("pul", "Xpul_d2", "Y"), tap_g("pul", "Xtg_out_n"), tap_g("pul", "Xtg_dm_p"), tap_g("pul", "Xtg_dum_p")], 36.84, 12.6, 41.6, None),
        ("pul_b",        [p2("pul_b", "Xpulb_d2", "Y"), tap_g("pul_b", "Xtg_out_p"), tap_g("pul_b", "Xtg_dm_n"), tap_g("pul_b", "Xtg_dum_n")], 38.40, 12.6, 41.6, None),
        ("ota_out",      [tap_sd("ota_out", "Xsb", "D"), tap_sd("ota_out", "Xslb", "D"), tap_sd("ota_out", "Xtg_out_n", "S"), tap_sd("ota_out", "Xtg_out_p", "S"), tap_sd("ota_out", "Xtg_dum_n", "S"), tap_sd("ota_out", "Xtg_dum_p", "S")], 30.60, 12.6, 41.6, None),
        ("dum",          [mim_c1_pts["Xcdum"], tap_sd("dum", "Xdb", "D"), tap_g("dum", "Xdb"), tap_sd("dum", "Xdlb", "D"), tap_sd("dum", "Xtg_dum_n", "D"), tap_sd("dum", "Xtg_dum_p", "D")], 31.38, 12.6, 41.6, None),
    ]
    ap_pins = [tap_sd("ap", "Xp2", "D"), tap_sd("ap", "Xlp2", "D")]
    an_pins = [tap_sd("an", "Xn2", "D"), tap_sd("an", "Xln2", "D")]
    vc_pins = [tap_sd("vctrl_ss", "Xtg_out_n", "D"), tap_sd("vctrl_ss", "Xtg_out_p", "D"),
               tap_sd("vctrl_ss", "Xtg_dm_n", "SD"), tap_sd("vctrl_ss", "Xtg_dm_p", "SD"),
               tap_g("vctrl_ss", "Xda")]

    # =========================================================================
    # 5B. ROUTE ALL POWER, TAIL & SIGNAL NETS CONFLICT-FREE (every pin protected!)
    # =========================================================================
    # 1. Dedicated M4 vertical trunks for sspd_mode_en (x=0.35) and mode_b (x=1.15)
    for xm4, ys_tap, net in ((x_mode_m4, (6.00, 17.34, 36.06), "sspd_mode_en"),
                             (x_modb_m4, (6.78, 18.12, 37.62), "mode_b")):
        rt.wire(net, "metal4", [(xm4, min(ys_tap)), (xm4, max(ys_tap))], 0.52)
        for yt in ys_tap:
            rt.via3(net, xm4, yt)

    # 2. Power drops (ALL conflict-checked against pre-tapped pins!)
    # Row N1 VSS -> straight down to y_vss
    for pt in n1_vss_pts:
        rt.wire("vss", "metal2", [pt, (pt[0], y_vss)], 0.26)
        rt.via1("vss", pt[0], y_vss)
    # Row N3 VSS -> M3 at y=23.58 -> drop on free M2 lane to y_vss
    x_vss_mid = rt.find_free_m2_x("vss", 10.60, y_vss + 0.90, 23.58, max_shift=5.0, hw=0.16)
    rt.via1("vss", x_vss_mid, y_vss)
    rt.wire("vss", "metal2", [(x_vss_mid, y_vss), (x_vss_mid, 23.58)], 0.28)
    rt.route_net_hv("vss", n3_vss_pts + eq_vss_pts + [(x_vss_mid, 23.58)], 23.58, 12.6, 41.6, force_y=23.58)
    # MIM C2 grounded plates (Xcsp, Xcsn, Xcdum) -> free M2 trunks up to y=44.60, jog inside C2 M3 plate if needed!
    for mnm, xm2_pref, tab_dx in (("Xcsp", 30.20, 3.00), ("Xcsn", 39.00, 3.00), ("Xcdum", 59.20, 3.20)):
        mx, my, _, _, _ = mim_pos[mnm]
        c2_py = grid(my - 2.00)  # 44.60 (well above all transistors!)
        xv2 = grid(mx + tab_dx)  # strictly on right M3 tab OUTSIDE mimcap (>0.9 um capm.8 clearance!)
        xm2 = rt.find_free_m2_x("vss", xm2_pref, y_vss + 0.90, c2_py, max_shift=2.5, hw=0.16)
        rt.via1("vss", xm2, y_vss)
        rt.wire("vss", "metal2", [(xm2, y_vss), (xm2, c2_py), (xv2, c2_py)], 0.26)
        c.via2(xv2, c2_py)
        rt.add_obs("vss", "metal2", xv2 - 0.20, c2_py - 0.20, xv2 + 0.20, c2_py + 0.20)
        rt.add_obs("vss", "via2", xv2 - 0.14, c2_py - 0.14, xv2 + 0.14, c2_py + 0.14)
    # Equalizer gate power ties via conflict-checked M2/HVRouter
    # eq_vss_pts routed cleanly onto shared M3 y=23.58 VSS bus below!
    # eq_vdd_pts routed cleanly onto shared M3 y=35.28 VDD bus below!
    # Row P2 VDD routed cleanly onto shared M3 y=35.28 VDD bus below!
    # Row P1 VDD -> collect on a clean M3 bus at y=35.28 and lift up via 3 conflict-free M2 trunks to y_vdd!
    vdd_trunks = []
    for xpref in (1.50, 22.60, 40.50, 58.30):
        xv = rt.find_free_m2_x("vdd", xpref, 35.28, y_vdd - 0.90, max_shift=3.0, hw=0.16)
        rt.wire("vdd", "metal2", [(xv, 35.28), (xv, y_vdd)], 0.30)
        vdd_trunks.append((xv, 35.28))
    rt.route_net_hv("vdd", p1_vdd_pts + p2_vdd_pts + eq_vdd_pts + vdd_trunks, 35.28, 12.6, 41.6, force_y=35.28)

    # 3. Tail switch -> tail mirror links (routed conflict-free via route_net_hv so NEVER hits gates!)
    for net, p1, p2_t in tail_links:
        rt.route_net_hv(net, [p1, p2_t], 16.56, 12.6, 22.2)

    # 4. ap & an -> Xcac_p.C2 / Xcac_n.C2 bottom M3 plates (strictly conflict-checked M2, before ap_ac/an_ac!)
    for mnm, pins, net in (("Xcac_p", ap_pins, "ap"), ("Xcac_n", an_pins, "an")):
        mx, my, _, _, _ = mim_pos[mnm]
        c2_py = grid(my - 2.00)  # 44.60
        xv2 = grid(mx + 3.00)    # strictly on right M3 tab OUTSIDE mimcap (>0.9 um capm.8 clearance!)
        x_esc = rt.find_free_m2_x(net, xv2, 41.52, c2_py, max_shift=3.5, hw=0.16)
        c.via2(xv2, c2_py)
        rt.add_obs(net, "metal2", xv2 - 0.20, c2_py - 0.20, xv2 + 0.20, c2_py + 0.20)
        rt.add_obs(net, "via2", xv2 - 0.14, c2_py - 0.14, xv2 + 0.14, c2_py + 0.14)
        rt.wire(net, "metal2", [(xv2, c2_py), (x_esc, c2_py), (x_esc, 41.52)], 0.24)
        rt.route_net_hv(net, pins + [(x_esc, 41.52)], 29.82, 12.6, 41.6)

    # 5. All signal nets
    for net, pts, ypref, ymin, ymax, fy in net_specs:
        rt.route_net_hv(net, pts, ypref, ymin, ymax, force_y=fy)

    # 6. vctrl_ss -> right edge x_out_port!
    y_vc = rt.find_free_m3("vctrl_ss", min(p[0] for p in vc_pins), x_out_port, 27.48, 12.6, 41.6)
    rt.route_net_hv("vctrl_ss", vc_pins + [(x_out_port, y_vc)], y_vc, 12.6, 41.6, force_y=y_vc)

    # =========================================================================
    # 6. EXPORT ALL 13 EXACT PORTS (M5 = 0%!)
    # =========================================================================
    pin_map = {
        "clkp":         ("metal3", x_in_port,  27.48),
        "clkn":         ("metal3", x_in_port,  28.26),
        "ref":          ("metal3", x_in_port,   1.96),
        "rst_b":        ("metal3", x_in_port,   0.40),
        "ibias":        ("metal3", x_out_port, 22.80),
        "sspd_mode_en": ("metal3", x_in_port,   6.00),
        "lock_det":     ("metal3", x_in_port,   3.52),
        "vctrl_ok":     ("metal3", x_in_port,   5.08),
        "vctrl_ss":     ("metal3", x_out_port, y_vc),
        "sspd_active":  ("metal3", x_out_port,  7.56),
        "cp_active":    ("metal3", x_out_port,  1.18),
        "vdd":          ("metal3", x_out_port, y_vdd),
        "vss":          ("metal3", x_in_port,  y_vss),
    }
    for pname, (lyr, px, py) in pin_map.items():
        c.port(pname, lyr, px, py)

    assert "metal5" not in c.rects and "via4" not in c.rects, "M5 MUST be 0%!"

    issues = rt.check_all()
    if issues:
        print(f"ROUTER PRECHECK ({len(issues)}):", file=sys.stderr)
        for s in issues[:25]:
            print("  ", s, file=sys.stderr)

    mag_path = w / f"{cell}.mag"
    c.write(mag_path)
    shutil.rmtree(pwork, ignore_errors=True)

    # =========================================================================
    # 7. MANDATORY SIGNOFF: Magic Full DRC + Netgen LVS + CPEX (0.01) + GDS + PNG
    # =========================================================================
    ref_path = w / f"{cell}_ref.spice"
    make_flat_ref_spice(ref_path)

    proc = subprocess.run(
        [sys.executable, str(REPO / "verification/layout/check.py"),
         str(w), cell, "--ref", str(ref_path)],
        cwd=REPO, capture_output=True, text=True, check=False,
    )
    log = proc.stdout + proc.stderr
    (w / "check.log").write_text(log)
    print(log)

    cpex_tcl = w / "_cpex_gds.tcl"
    cpex_tcl.write_text(
        "\n".join([
            "drc off",
            f"cd {w}",
            f"load {cell}",
            "select top cell",
            "extract all",
            "ext2spice lvs",
            "ext2spice cthresh 0.01",
            f"ext2spice -o {cell}_cpex.spice",
            f"gds write {cell}.gds",
            "quit -noprompt",
        ]) + "\n"
    )
    mu.run_magic(cpex_tcl, w).need("cpex+gds")

    subprocess.run(
        [sys.executable, str(REPO / "verification/layout/plot_mag.py"),
         str(mag_path), str(w / f"{cell}.png")],
        cwd=REPO, check=True, capture_output=True,
    )

    drc_m = re.search(r"^DRC_TOTAL (\d+)", log, re.M)
    ports_m = re.search(r"^LVS_EXPORTED_PORTS (.+)$", log, re.M)
    bx1, by1, bx2, by2 = Cell.read(mag_path).bbox()
    lvs_spice = (w / f"{cell}_lvs.spice").read_text() if (w / f"{cell}_lvs.spice").exists() else ""
    models = dict(Counter(re.findall(r"^X[^\n]*?\b(sky130_fd_pr__\w+)\b", lvs_spice, re.M)))

    summary = {
        "cell": cell,
        "checker_exit": proc.returncode,
        "drc_boxes": int(drc_m[1]) if drc_m else None,
        "lvs_match": "LVS_MATCH True" in log,
        "lvs_property_errors": "LVS_PROPERTY_ERRORS True" in log,
        "lvs_disconnected": "LVS_DISCONNECTED none" not in log,
        "exported_ports": ports_m[1].split() if ports_m else [],
        "bbox_um": [round(bx1, 3), round(by1, 3), round(bx2, 3), round(by2, 3)],
        "size_um": [round(bx2 - bx1, 3), round(by2 - by1, 3)],
        "area_um2": round((bx2 - bx1) * (by2 - by1), 2),
        "m5_pct": 0.0,
        "pins": {k: {"layer": lyr, "x_um": px, "y_um": py} for k, (lyr, px, py) in pin_map.items()},
        "extracted_models": models,
    }
    (w / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return summary


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--output-dir", type=Path, default=Path(__file__).resolve().parent / "variants")
    args = ap.parse_args()
    out = args.output_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    r = build_sspd_5g(out)
    print(json.dumps(r, indent=2))
    if r["checker_exit"] != 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
