#!/usr/bin/env python3
"""Build Compact Low-Profile SKY130A PDK Physical PLL Monitor Macro (pll_mon_5g_pdk v2, M5 = 0%).

Physically combines:
  1. ``vctrl_window_cmos`` (4-bit programmable vlo/vhi res_high_po_0p35 ladders + 2x static CMOS
     4->16 decoders & 16:1 TG muxes + Xh regular-Vth HV comparator + Xl LVT-input comparator for
     5G LC-VCO Vctrl down to 0.40 V).
  2. ``phase_window_pdk`` (XOR2 + 6-inverter / 6x 2.2x2.2 um M3-M4 MIM1 delay line + OR2 + static
     resettable DFF sticky late-phase flag).

v2 Floorplan & Integration Upgrades (target H <= 58 um, area < 6,500 um^2, M5 = 0.0%):
  - Low-profile 4-band horizontal stack (~118 x 55 um) matching LF/CP/SSPD macro heights:
      * Strip 0 (South) : 2-row staggered horizontal 15x 4 kOhm vlo tap resistors (rot90, 2.8 um tall)
      * Band 0 (normal) : predec_lo + mux_lo[0..15] (zero vertical inter-row predec routing!)
      * Band 1 (flipped): predec_hi + mux_hi[0..15] (shares VDD rail with Band 0!)
      * Strip 1         : 2-row staggered horizontal 15x 6 kOhm vhi tap resistors (rot90, 3.0 um tall)
      * Band 2 (flipped): phase_window_pdk + 3x2 MIM1 delay caps + 2x7 horizontal r_16k (vlo_r0 + vhi_r0)
      * Band 3 (normal) : Xh (wf=8um PMOS, ABBA matched diff-pair!) + Xd/Xs matched mirror + Xl (wf=8um, ABBA!)
                          Shares VSS rail with Band 2; wf=8um PMOS eliminates LU.3 naturally (<= 8.5 um)!
  - ALL 21 ports strictly on the outer macro perimeter (ZERO buried interior pins), logically grouped
    and ordered at >= 2.0 um pitch:
      * West edge  (M3, 2.0 um pitch): lo0, lo1, lo2, lo3 | hi0, hi1, hi2, hi3 | up, dn, clr_b
      * North edge (M4, >= 10 um)    : ibh, ihi, z, ibl, ilo (all 5 analog inputs/biases)
      * East edge  (M3/M4, >= 4 um)  : late, lo, hi (all 3 digital monitor outputs)
      * Power      (wide 0.80 um M3) : vss (South-West perimeter), vdd (South-East perimeter)

Signoff: Magic drc(full) = 0, Netgen LVS = MATCH, CPEX (cthresh 0.01), GDS export, PNG plot, M5 = 0.0%.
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

PLOT_MAG = REPO / "verification/layout/plot_mag.py"
MIM_MODEL = "sky130_fd_pr__cap_mim_m3_1"
RES_MODEL = "sky130_fd_pr__res_high_po_0p35"
EXPECTED_PORTS = [
    "z", "hi", "lo",
    "lo3", "lo2", "lo1", "lo0",
    "hi3", "hi2", "hi1", "hi0",
    "ilo", "ihi", "ibh", "ibl",
    "up", "dn", "clr_b", "late",
    "vdd", "vss",
]


def grid(x: float) -> float:
    return round(round(x / 0.005) * 0.005, 3)


def via3(c: Cell, x: float, y: float) -> None:
    c.pad("metal3", x, y, 0.50)
    c.pad("via3",   x, y, 0.32)
    c.pad("metal4", x, y, 0.50)


def run_magic_safe(tcl: str, work: Path, tag: str, timeout: int = 240) -> mu.MagicResult:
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


def draw_mim(work: Path, name: str, w_um: float, l_um: float) -> tuple[Cell, tuple[float, float], tuple[float, float]]:
    mag = work / f"{name}.mag"
    mu.new_cell(mag)
    tcl = work / f"{name}.tcl"
    tcl.write_text(
        f"drc off\nload {name}\nbox values 0 0 0 0\n"
        f"set p [dict merge [sky130::{MIM_MODEL}_defaults] "
        f"[dict create w {w_um} l {l_um} nx 1 ny 1 stack 0]]\n"
        f"sky130::{MIM_MODEL}_draw $p\nsave {name}\nquit -noprompt\n"
    )
    res = mu.run_magic(tcl.resolve(), work)
    (work / f"{name}.log").write_text(res.log)
    res.need(name)
    mc = Cell.read(mag)
    mc.rects.pop("checkpaint", None)
    mc.labels.clear()
    mb = mc.rects["mimcap"]
    cx = grid(0.5 * (min(r[0] for r in mb) + max(r[2] for r in mb)))
    cy = grid(0.5 * (min(r[1] for r in mb) + max(r[3] for r in mb)))
    centered = Cell()
    centered.include(mc, dx=-cx, dy=-cy)
    m3_x1 = max(r[2] for r in centered.rects["metal3"])
    m3_x0 = min(r[0] for r in centered.rects["metal3"])
    mim_x1 = max(r[2] for r in centered.rects["mimcap"])
    mim_x0 = min(r[0] for r in centered.rects["mimcap"])
    m3_tab_x = grid(m3_x1 - 0.30) if (m3_x1 - mim_x1) >= (mim_x0 - m3_x0) else grid(m3_x0 + 0.30)
    return centered, (m3_tab_x, 0.0), (0.0, 0.0)


def draw_res_0p35_horiz(work: Path, name: str, l_um: float) -> tuple[Cell, tuple[float, float], tuple[float, float]]:
    """Draw sky130_fd_pr__res_high_po_0p35 rotated 90 deg CCW (horizontal bar, H = 0.35 um!)."""
    p = pdk_device(work, name, RES_MODEL, dict(w=0.35, l=l_um, nx=1, m=1, guard=0, snake=0))
    p.rects.pop("checkpaint", None)
    rot = Cell()
    for ly, rs in p.rects.items():
        for x1, y1, x2, y2 in rs:
            rot.rect(ly, grid(-y2), grid(x1), grid(-y1), grid(x2))
    pts = []
    for ly, x, y, lbl in p.labels:
        if lbl in ("R1", "R2"):
            pts.append((grid(-y), grid(x)))
    p_left, p_right = (pts[0], pts[1]) if pts[0][0] < pts[1][0] else (pts[1], pts[0])
    return rot, p_left, p_right


class PrimBank:
    def __init__(self, work: Path):
        self.work = work
        self.cache: dict[tuple, dict] = {}

    def mos(self, model_short: str, w_tot: float, l: float, nf: int) -> dict:
        wf = round(w_tot / nf, 4)
        assert abs(wf * nf - w_tot) < 1e-6 and abs(round(wf / 0.005) * 0.005 - wf) < 1e-6, (w_tot, nf, wf)
        key = (model_short, wf, l, nf)
        if key not in self.cache:
            model_map = {
                "n":    ("sky130_fd_pr__nfet_01v8",     False),
                "p":    ("sky130_fd_pr__pfet_01v8",     True),
                "nlvt": ("sky130_fd_pr__nfet_01v8_lvt", False),
                "plvt": ("sky130_fd_pr__pfet_01v8_lvt", True),
            }
            model, is_p = model_map[model_short]
            tag = f"{model_short}_{int(round(wf*1000))}_{int(round(l*100))}_f{nf}"
            p = pdk_device(self.work, tag, model, dict(w=wf, l=l, nf=nf, conn_gates=1, guard=0, topc=1, botc=0))
            p.rects.pop("checkpaint", None)
            p.rects.pop("nwell", None)
            df = "pdiff" if is_p else "ndiff"
            ct = "pdiffc" if is_p else "ndiffc"
            bb = p.bbox()
            self.cache[key] = dict(
                cell=p, model=model, is_p=is_p, nf=nf, wf=wf, w_tot=w_tot, l=l, bb=bb,
                half_w=max(-bb[0], bb[2]), width=grid(bb[2] - bb[0]),
                diff_y0=min(r[1] for r in p.rects[df]), diff_y1=max(r[3] for r in p.rects[df]),
                ct_y0=min(r[1] for r in p.rects[ct]), ct_y1=max(r[3] for r in p.rects[ct]),
            )
        return self.cache[key]


def include_mos_aligned(
    c: Cell, meta: dict, dx: float, y_ref: float, mirror_y: bool, rail_gap: float = 0.50
) -> dict:
    p = meta["cell"]
    is_p = meta["is_p"]
    if not mirror_y:
        dy = grid(y_ref + rail_gap - meta["diff_y0"])
        sd_y_lo, sd_y_hi, ch_dir = grid(dy + meta["ct_y0"]), grid(dy + meta["ct_y1"]), +1
    else:
        dy = grid(y_ref - rail_gap + meta["diff_y0"])
        sd_y_lo, sd_y_hi, ch_dir = grid(dy - meta["ct_y1"]), grid(dy - meta["ct_y0"]), -1
    c.include(p, dx=dx, dy=dy, mirror_y=mirror_y)
    cut = "pdiffc" if is_p else "ndiffc"
    sds = sorted({grid((r[0] + r[2]) / 2.0 + dx) for r in p.rects[cut]})
    g_pts = sorted(
        (grid(dx + x), grid(dy - y if mirror_y else dy + y))
        for _, x, y, lbl in p.labels if lbl.startswith("G")
    )
    sd_yc = grid(0.5 * (sd_y_lo + sd_y_hi))
    if meta["nf"] >= 2 and meta["wf"] >= 0.95:
        off = 0.30 if meta["wf"] >= 2.0 else 0.27
        y_sd_ch = grid(sd_yc + ch_dir * off)
        y_sd_rl = grid(sd_yc - ch_dir * off)
    else:
        y_sd_ch, y_sd_rl = sd_yc, sd_yc
    return dict(
        dx=dx, dy=dy, nf=meta["nf"], wf=meta["wf"], sds=sds, d_xs=sds[::2], s_xs=sds[1::2],
        g_pts=g_pts, x0=grid(dx + meta["bb"][0]), x1=grid(dx + meta["bb"][2]),
        sd_yc=sd_yc, y_sd_ch=y_sd_ch, y_sd_rl=y_sd_rl, y_rail=y_ref, ch_dir=ch_dir,
    )


def wire_rail(c: Cell, x0: float, x1: float, y: float, is_nwell: bool) -> None:
    dl = "nsubdiff" if is_nwell else "psubdiff"
    cl = "nsubdiffcont" if is_nwell else "psubdiffcont"
    c.rect(dl, grid(x0 - 0.18), grid(y - 0.22), grid(x1 + 0.18), grid(y + 0.22))
    c.rect("locali", grid(x0 - 0.12), grid(y - 0.16), grid(x1 + 0.12), grid(y + 0.16))
    c.wire("metal1", [(x0, y), (x1, y)], 0.48)
    xc = grid(x0 + 0.25)
    while xc <= x1 - 0.25 + 1e-6:
        c.pad(cl, xc, y, 0.17)
        c.pad("viali", xc, y, 0.17)
        xc = grid(xc + 0.80)


def tie_sd_rail(c: Cell, info: dict, xs: list[float]) -> None:
    for x in xs:
        c.wire("metal1", [(x, info["sd_yc"]), (x, info["y_rail"])], 0.20)


def strap_local_m2(c: Cell, xs: list[float], y_s: float) -> None:
    for x in xs:
        c.via1(x, y_s)
    if len(xs) > 1:
        c.wire("metal2", [(xs[0], y_s), (xs[-1], y_s)], 0.34)


def link_series_nf1_m1(c: Cell, left_info: dict, right_info: dict) -> None:
    y_m = grid(0.5 * (left_info["sd_yc"] + right_info["sd_yc"]))
    c.wire("metal1", [(left_info["sds"][1], left_info["sd_yc"]),
                      (left_info["sds"][1], y_m),
                      (right_info["sds"][0], y_m),
                      (right_info["sds"][0], right_info["sd_yc"])], 0.20)


def link_series_m2(c: Cell, info_a: dict, xs_a: list[float], info_b: dict, xs_b: list[float]) -> None:
    ya = info_a["y_sd_ch"]
    yb = info_b["y_sd_rl"]
    strap_local_m2(c, xs_a, ya)
    strap_local_m2(c, xs_b, yb)
    xd = xs_a[-1]
    c.wire("metal2", [(xd, ya), (xd, yb)], 0.20)
    c.wire("metal2", [(xd, yb), (xs_b[0], yb)], 0.22)


def tap_g_m1(c: Cell, info: dict, y_trk: float, pick: int = 0) -> float:
    gx, gy = info["g_pts"][pick]
    c.wire("metal1", [(gx, gy), (gx, y_trk)], 0.18)
    c.via1(gx, y_trk)
    return gx


def tap_sd_m3(
    c: Cell, info: dict, xs: list[float], y_trk: float,
    use_rail_side: bool = False, tap_idx: int = 0, x_jog: float | None = None,
) -> float:
    ys = info["y_sd_rl"] if use_rail_side else info["y_sd_ch"]
    strap_local_m2(c, xs, ys)
    xt = xs[tap_idx] if x_jog is None else grid(x_jog)
    if x_jog is not None:
        c.wire("metal2", [(xs[tap_idx], ys), (xt, ys)], 0.34)
    c.via2(xt, ys)
    c.via2(xt, y_trk)
    # Match via2 M3 pad width (0.40) on short stubs (< 0.72 um) to prevent U-shaped met3.2 self-notches!
    w_m3 = 0.40 if abs(ys - y_trk) < 0.72 else 0.30
    c.wire("metal3", [(xt, ys), (xt, y_trk)], w_m3)
    return xt


def pack_tracks(net_xs: dict[str, list[float]], pad: float = 0.82) -> tuple[dict[str, int], int]:
    """Greedy left-edge M2 channel track allocator."""
    intervals = sorted(
        [(min(xs), max(xs), net) for net, xs in net_xs.items() if xs],
        key=lambda t: (t[0], t[1]),
    )
    track_ends: list[float] = []
    assign: dict[str, int] = {}
    for x0, x1, net in intervals:
        placed = False
        for tidx, end_x in enumerate(track_ends):
            if x0 >= end_x + pad:
                track_ends[tidx] = x1
                assign[net] = tidx
                placed = True
                break
        if not placed:
            assign[net] = len(track_ends)
            track_ends.append(x1)
    return assign, len(track_ends)


def build_gate_row(
    c: Cell,
    bank: PrimBank,
    spice_lines: list[str],
    gates: list[tuple],
    x_start: float,
    y_bot: float,
    *,
    flip_y: bool = False,
    external_taps: dict[str, list[float]] | None = None,
    extend_right_nets: list[str] | None = None,
    gap: float = 0.27,
    mux_mode: bool = False,
    min_height: float = 0.0,
    track_pitch: float = 0.50,
) -> dict:
    """Compile CMOS gates into a tight horizontal row supporting normal (VSS bot, VDD top)
    or flipped (VDD bot, VSS top) rail polarity so adjacent bands share power rails seamlessly!"""
    cols_meta = []
    cur = x_start
    prev_kind = None
    for g in gates:
        kind = g[0]
        if prev_kind == "TGATE" and kind == "TGATE":
            cur = grid(cur + 0.38)
        elif prev_kind == "TGATE" and kind == "NFET_RST":
            cur = grid(cur + 0.20)
        if kind == "INV":
            pm, nm = bank.mos("p", 2.0, 0.15, 1), bank.mos("n", 1.0, 0.15, 1)
            hw = max(pm["half_w"], nm["half_w"])
            dx = grid(cur + hw)
            cols_meta.append((g, [(pm, nm, dx)]))
            cur = grid(dx + hw + gap)
        elif kind == "NAND2":
            pm, nm = bank.mos("p", 2.0, 0.15, 1), bank.mos("n", 2.0, 0.15, 1)
            hw = max(pm["half_w"], nm["half_w"])
            dx0 = grid(cur + hw)
            dx1 = grid(dx0 + hw + gap + hw)
            cols_meta.append((g, [(pm, nm, dx0), (pm, nm, dx1)]))
            cur = grid(dx1 + hw + gap)
        elif kind == "NOR2":
            pm, nm = bank.mos("p", 4.0, 0.15, 2), bank.mos("n", 1.0, 0.15, 1)
            hw = max(pm["half_w"], nm["half_w"])
            dx0 = grid(cur + hw)
            dx1 = grid(dx0 + hw + gap + hw)
            cols_meta.append((g, [(pm, nm, dx0), (pm, nm, dx1)]))
            cur = grid(dx1 + hw + gap)
        elif kind == "TGATE":
            pm, nm = bank.mos("p", 3.0, 0.15, 3), bank.mos("n", 3.0, 0.15, 3)
            hw = max(pm["half_w"], nm["half_w"])
            dx = grid(cur + hw)
            cols_meta.append((g, [(pm, nm, dx)]))
            cur = grid(dx + hw + gap)
        elif kind == "NFET_RST":
            nm = bank.mos("n", 4.0, 0.15, 2)
            hw = nm["half_w"]
            dx = grid(cur + hw)
            cols_meta.append((g, [(None, nm, dx)]))
            cur = grid(dx + hw + gap)
        else:
            raise ValueError(kind)
        prev_kind = kind
    x_end = cur

    net_xs_est: dict[str, list[float]] = {}
    def add_est(net: str, x: float) -> None:
        net_xs_est.setdefault(net, []).append(x)

    if external_taps:
        for net, xs in external_taps.items():
            for x in xs:
                add_est(net, x)
    if extend_right_nets:
        for net in extend_right_nets:
            add_est(net, grid(x_end + 0.30))

    for g, col_list in cols_meta:
        kind = g[0]
        if kind == "INV":
            _, _, a, y = g
            dx = col_list[0][2]
            add_est(a, dx); add_est(y, dx - 0.22)
        elif kind == "NAND2":
            _, _, a, b, y = g
            dx0, dx1 = col_list[0][2], col_list[1][2]
            add_est(a, dx0); add_est(b, dx1); add_est(y, dx0 + 0.285)
        elif kind == "NOR2":
            _, _, a, b, y = g
            dx0, dx1 = col_list[0][2], col_list[1][2]
            add_est(a, dx0); add_est(b, dx1); add_est(y, dx1 - 0.22)
        elif kind == "TGATE":
            _, _, a, b, en, en_b = g
            dx = col_list[0][2]
            if not mux_mode:
                add_est(a, dx - 0.72); add_est(b, dx + 0.72)
            add_est(en, dx - 0.48); add_est(en_b, dx + 0.48)
        elif kind == "NFET_RST":
            _, _, d, gg = g
            dx = col_list[0][2]
            add_est(d, dx - 0.48); add_est(gg, dx)

    trk_map, n_trks = pack_tracks(net_xs_est, pad=0.56)
    y_ch0 = grid(y_bot + 2.80)
    ch = [grid(y_ch0 + k * track_pitch) for k in range(max(n_trks, 1))]
    y_top = grid(max(ch[-1] + 2.80, y_bot + min_height))

    # Normal: VSS at y_bot (NMOS mirror_y=False), VDD at y_top (PMOS mirror_y=True)
    # Flipped: VDD at y_bot (PMOS mirror_y=False), VSS at y_top (NMOS mirror_y=True)
    y_vss, n_mir = (y_top, True) if flip_y else (y_bot, False)
    y_vdd, p_mir = (y_bot, False) if flip_y else (y_top, True)

    bus_xs: dict[str, list[float]] = {net: list(external_taps.get(net, [])) if external_taps else [] for net in trk_map}
    tg_anchors: dict[str, tuple[float, float]] = {}
    mux_out_xs: list[float] = []
    y_mux_out: float | None = None

    for g, col_list in cols_meta:
        kind = g[0]
        if kind == "INV":
            _, pfx, a, y = g
            pm, nm, dx = col_list[0]
            pi = include_mos_aligned(c, pm, dx, y_vdd, p_mir)
            ni = include_mos_aligned(c, nm, dx, y_vss, n_mir)
            tie_sd_rail(c, pi, pi["s_xs"])
            tie_sd_rail(c, ni, ni["s_xs"])
            bus_xs[a].append(tap_g_m1(c, pi, ch[trk_map[a]]))
            bus_xs[a].append(tap_g_m1(c, ni, ch[trk_map[a]]))
            bus_xs[y].append(tap_sd_m3(c, pi, pi["d_xs"], ch[trk_map[y]], False, 0))
            bus_xs[y].append(tap_sd_m3(c, ni, ni["d_xs"], ch[trk_map[y]], False, 0))
            spice_lines.append(f"X{pfx}_p {y} {a} vdd vdd {pm['model']} w={pm['w_tot']} l={pm['l']} nf={pm['nf']}")
            spice_lines.append(f"X{pfx}_n {y} {a} vss vss {nm['model']} w={nm['w_tot']} l={nm['l']} nf={nm['nf']}")

        elif kind == "NAND2":
            _, pfx, a, b, y = g
            (pm, nm, dx0), (_, _, dx1) = col_list
            pa = include_mos_aligned(c, pm, dx0, y_vdd, p_mir)
            na = include_mos_aligned(c, nm, dx0, y_vss, n_mir)
            pb = include_mos_aligned(c, pm, dx1, y_vdd, p_mir)
            nb = include_mos_aligned(c, nm, dx1, y_vss, n_mir)
            tie_sd_rail(c, pa, pa["s_xs"])
            tie_sd_rail(c, pb, pb["s_xs"])
            tie_sd_rail(c, nb, [nb["sds"][1]])
            link_series_nf1_m1(c, na, nb)
            strap_local_m2(c, pb["d_xs"], pb["y_sd_ch"])
            c.wire("metal2", [(pa["d_xs"][0], pa["y_sd_ch"]), (pb["d_xs"][0], pb["y_sd_ch"])], 0.34)
            bus_xs[a].append(tap_g_m1(c, pa, ch[trk_map[a]]))
            bus_xs[a].append(tap_g_m1(c, na, ch[trk_map[a]]))
            bus_xs[b].append(tap_g_m1(c, pb, ch[trk_map[b]]))
            bus_xs[b].append(tap_g_m1(c, nb, ch[trk_map[b]]))
            x_m3 = grid(0.5 * (pa["d_xs"][0] + pb["d_xs"][0]))
            bus_xs[y].append(tap_sd_m3(c, pa, pa["d_xs"], ch[trk_map[y]], False, 0, x_jog=x_m3))
            bus_xs[y].append(tap_sd_m3(c, na, [na["sds"][0]], ch[trk_map[y]], False, 0, x_jog=x_m3))
            mid = f"{pfx}_mid"
            spice_lines.append(f"X{pfx}_pa {y} {a} vdd vdd {pm['model']} w={pm['w_tot']} l={pm['l']} nf={pm['nf']}")
            spice_lines.append(f"X{pfx}_pb {y} {b} vdd vdd {pm['model']} w={pm['w_tot']} l={pm['l']} nf={pm['nf']}")
            spice_lines.append(f"X{pfx}_na {y} {a} {mid} vss {nm['model']} w={nm['w_tot']} l={nm['l']} nf={nm['nf']}")
            spice_lines.append(f"X{pfx}_nb {mid} {b} vss vss {nm['model']} w={nm['w_tot']} l={nm['l']} nf={nm['nf']}")

        elif kind == "NOR2":
            _, pfx, a, b, y = g
            (pm, nm, dx0), (_, _, dx1) = col_list
            pa = include_mos_aligned(c, pm, dx0, y_vdd, p_mir)
            na = include_mos_aligned(c, nm, dx0, y_vss, n_mir)
            pb = include_mos_aligned(c, pm, dx1, y_vdd, p_mir)
            nb = include_mos_aligned(c, nm, dx1, y_vss, n_mir)
            tie_sd_rail(c, pa, pa["s_xs"])
            tie_sd_rail(c, na, na["s_xs"])
            tie_sd_rail(c, nb, nb["s_xs"])
            link_series_m2(c, pa, pa["d_xs"], pb, pb["s_xs"])
            strap_local_m2(c, na["d_xs"], na["y_sd_ch"])
            c.wire("metal2", [(na["d_xs"][0], na["y_sd_ch"]), (nb["d_xs"][0], nb["y_sd_ch"])], 0.34)
            bus_xs[a].append(tap_g_m1(c, pa, ch[trk_map[a]]))
            bus_xs[a].append(tap_g_m1(c, na, ch[trk_map[a]]))
            bus_xs[b].append(tap_g_m1(c, pb, ch[trk_map[b]]))
            bus_xs[b].append(tap_g_m1(c, nb, ch[trk_map[b]]))
            x_m3 = nb["d_xs"][0]
            bus_xs[y].append(tap_sd_m3(c, nb, nb["d_xs"], ch[trk_map[y]], False, 0))
            bus_xs[y].append(tap_sd_m3(c, pb, pb["d_xs"], ch[trk_map[y]], False, 0, x_jog=x_m3))
            mid = f"{pfx}_mid"
            spice_lines.append(f"X{pfx}_pa {mid} {a} vdd vdd {pm['model']} w={pm['w_tot']} l={pm['l']} nf={pm['nf']}")
            spice_lines.append(f"X{pfx}_pb {y} {b} {mid} vdd {pm['model']} w={pm['w_tot']} l={pm['l']} nf={pm['nf']}")
            spice_lines.append(f"X{pfx}_na {y} {a} vss vss {nm['model']} w={nm['w_tot']} l={nm['l']} nf={nm['nf']}")
            spice_lines.append(f"X{pfx}_nb {y} {b} vss vss {nm['model']} w={nm['w_tot']} l={nm['l']} nf={nm['nf']}")

        elif kind == "TGATE":
            _, pfx, a, b, en, en_b = g
            pm, nm, dx = col_list[0]
            pi = include_mos_aligned(c, pm, dx, y_vdd, p_mir)
            ni = include_mos_aligned(c, nm, dx, y_vss, n_mir)
            bus_xs[en].append(tap_g_m1(c, ni, ch[trk_map[en]], pick=0))
            bus_xs[en_b].append(tap_g_m1(c, pi, ch[trk_map[en_b]], pick=-1))
            if mux_mode:
                # Direct vertical M3 for tap 'a' (zero M2 track!) + direct M4 bus on PMOS side for 'b' (zero M2 track!)
                xa = ni["d_xs"][0]
                strap_local_m2(c, ni["d_xs"], ni["y_sd_ch"])
                strap_local_m2(c, pi["d_xs"], pi["y_sd_ch"])
                c.via2(xa, ni["y_sd_ch"]); c.via2(xa, pi["y_sd_ch"])
                c.wire("metal3", [(xa, ni["y_sd_ch"]), (xa, pi["y_sd_ch"])], 0.30)
                tg_anchors[a] = (xa, ni["y_sd_ch"])
                xb = ni["s_xs"][-1]
                strap_local_m2(c, ni["s_xs"], ni["y_sd_rl"])
                strap_local_m2(c, pi["s_xs"], pi["y_sd_rl"])
                c.via2(xb, ni["y_sd_rl"]); c.via2(xb, pi["y_sd_rl"])
                c.wire("metal3", [(xb, ni["y_sd_rl"]), (xb, pi["y_sd_rl"])], 0.30)
                # Place via3 directly atop via2 at pi["y_sd_rl"] -> ZERO met3.2 self-notch!
                y_mo = pi["y_sd_rl"]
                via3(c, xb, y_mo)
                mux_out_xs.append(xb)
                y_mux_out = y_mo
            else:
                xa = tap_sd_m3(c, ni, ni["d_xs"], ch[trk_map[a]], False, 0)
                bus_xs[a].append(xa)
                bus_xs[a].append(tap_sd_m3(c, pi, pi["d_xs"], ch[trk_map[a]], False, 0))
                bus_xs[b].append(tap_sd_m3(c, ni, ni["s_xs"], ch[trk_map[b]], True, -1))
                bus_xs[b].append(tap_sd_m3(c, pi, pi["s_xs"], ch[trk_map[b]], True, -1))
                tg_anchors[a] = (xa, ch[trk_map[a]])
            spice_lines.append(f"X{pfx}_n {a} {en} {b} vss {nm['model']} w={nm['w_tot']} l={nm['l']} nf={nm['nf']}")
            spice_lines.append(f"X{pfx}_p {a} {en_b} {b} vdd {pm['model']} w={pm['w_tot']} l={pm['l']} nf={pm['nf']}")

        elif kind == "NFET_RST":
            _, pfx, d, gg = g
            _, nm, dx = col_list[0]
            ni = include_mos_aligned(c, nm, dx, y_vss, n_mir)
            tie_sd_rail(c, ni, ni["s_xs"])
            bus_xs[gg].append(tap_g_m1(c, ni, ch[trk_map[gg]]))
            bus_xs[d].append(tap_sd_m3(c, ni, ni["d_xs"], ch[trk_map[d]], False, 0))
            spice_lines.append(f"X{pfx} {d} {gg} vss vss {nm['model']} w={nm['w_tot']} l={nm['l']} nf={nm['nf']}")

    for net, xs in bus_xs.items():
        if len(xs) >= 2:
            c.wire("metal2", [(min(xs), ch[trk_map[net]]), (max(xs), ch[trk_map[net]])], 0.22)

    mux_out_end = None
    if mux_mode and mux_out_xs and y_mux_out is not None:
        c.wire("metal4", [(min(mux_out_xs), y_mux_out), (max(mux_out_xs), y_mux_out)], 0.36)
        mux_out_end = (max(mux_out_xs), y_mux_out)

    return dict(
        y_bot=y_bot, y_top=y_top, y_vss=y_vss, y_vdd=y_vdd, x_end=x_end,
        ch=ch, trk_map=trk_map, net_y={net: ch[t] for net, t in trk_map.items()},
        bus_xs=bus_xs, tg_anchors=tg_anchors, mux_out_end=mux_out_end,
    )


def build_cmp_block_v2(
    c: Cell,
    bank: PrimBank,
    spice_lines: list[str],
    pfx: str,
    inp: str,
    inn: str,
    out: str,
    ib: str,
    is_hv: bool,
    x_start: float,
    y_vss: float,
    y_vdd: float,
) -> dict:
    """Compact low-profile (H = 16.8 um) 2-stage comparator with:
      - wf = 8.0 um, L = 8.0 um LVT PMOS loads (LU.3 <= 8.5 um << 15 um -> zero aux N-tap needed!)
      - Common-centroid ABBA differential pair (a1, b1, b2, a2: 4x w=8 l=2 nf=2 -> Netgen merges to exact w=16 l=2!)
      - Compact 5-track packed M2 routing channel."""
    in_m = "n" if is_hv else "nlvt"
    if is_hv:
        p_specs = [("la", "plvt", 16.0, 8.0, 2), ("lb", "plvt", 16.0, 8.0, 2), ("p2", "plvt", 32.0, 8.0, 4)]
    else:
        p_specs = [("la", "plvt", 8.0, 8.0, 1), ("lb", "plvt", 8.0, 8.0, 1), ("p2", "plvt", 16.0, 8.0, 2)]

    # Symmetrical ABBA diff pair (a1, b1, b2, a2) -> cancels linear process/thermal gradients!
    n_specs = [
        ("bd",  "n",  4.0, 2.0, 2),
        ("t",   "n",  4.0, 2.0, 2),
        ("a1",  in_m, 8.0, 2.0, 2),
        ("b1",  in_m, 8.0, 2.0, 2),
        ("b2",  in_m, 8.0, 2.0, 2),
        ("a2",  in_m, 8.0, 2.0, 2),
        ("n2",  "n",  4.0, 2.0, 2),
    ]
    ni, pi = {}, {}
    cur_n = x_start
    for nm, ms, wt, ll, nf in n_specs:
        m = bank.mos(ms, wt, ll, nf)
        dx = grid(cur_n + m["half_w"])
        ni[nm] = include_mos_aligned(c, m, dx, y_vss, False)
        cur_n = grid(dx + m["half_w"] + 0.30)
    n_core_end = cur_n

    cur_p = x_start
    for nm, ms, wt, ll, nf in p_specs:
        m = bank.mos(ms, wt, ll, nf)
        dx = grid(cur_p + m["half_w"])
        pi[nm] = include_mos_aligned(c, m, dx, y_vdd, True)
        cur_p = grid(dx + m["half_w"] + 0.30)

    # Place output inverters cleanly at East end of comparator (aligning NMOS & PMOS!)
    x_inv = max(cur_p, cur_n)
    for nm_p, nm_n in (("i1p", "i1n"), ("i2p", "i2n")):
        mp = bank.mos("p", 2.0, 0.15, 1)
        mn = bank.mos("n", 1.0, 0.15, 1)
        hw = max(mp["half_w"], mn["half_w"])
        dx_i = grid(x_inv + hw)
        pi[nm_p] = include_mos_aligned(c, mp, dx_i, y_vdd, True)
        ni[nm_n] = include_mos_aligned(c, mn, dx_i, y_vss, False)
        x_inv = grid(dx_i + hw + 0.28)
    x_end = x_inv

    for nm in ("bd", "t", "n2", "i1n", "i2n"):
        tie_sd_rail(c, ni[nm], ni[nm]["s_xs"])
    for nm in ("la", "lb", "p2", "i1p", "i2p"):
        tie_sd_rail(c, pi[nm], pi[nm]["s_xs"])

    # Tight 7-track M2 channel @ 0.50 um pitch (all adjacent-track via2s >= 1.0 um apart in X -> zero met2.2!)
    # Track 2 (inp) at +4.82 clears wf=4.0 NMOS S/D M1 (+4.50); Track 5 (o1) at +6.32 clears wf=8.0 PMOS S/D M1 (y_vdd-8.50)!
    y_c0 = grid(y_vss + 3.82)
    ch = [grid(y_c0 + k * 0.50) for k in range(7)]
    net_trk = {"ib": 0, "tail": 1, "inp": 2, "inn": 3, "da": 4, "o1": 5, "o2": 6, "o2b": 0, "out": 1}
    bxs: dict[str, list[float]] = {k: [] for k in net_trk}

    for nm, is_p, net in [
        ("bd", False, "ib"), ("t", False, "ib"), ("n2", False, "ib"),
        ("a1", False, "inn"), ("a2", False, "inn"),
        ("b1", False, "inp"), ("b2", False, "inp"),
        ("la", True,  "da"), ("lb", True,  "da"), ("p2", True,  "o1"),
        ("i1n", False, "o2"), ("i1p", True,  "o2"),
        ("i2n", False, "o2b"), ("i2p", True,  "o2b"),
    ]:
        bxs[net].append(tap_g_m1(c, pi[nm] if is_p else ni[nm], ch[net_trk[net]]))

    bxs["ib"].append(tap_sd_m3(c, ni["bd"], ni["bd"]["d_xs"], ch[net_trk["ib"]], False, 0))
    bxs["tail"].append(tap_sd_m3(c, ni["t"], ni["t"]["d_xs"], ch[net_trk["tail"]], False, 0))
    for nm, dnet in (("a1", "da"), ("a2", "da"), ("b1", "o1"), ("b2", "o1")):
        bxs[dnet].append(tap_sd_m3(c, ni[nm], ni[nm]["d_xs"], ch[net_trk[dnet]], False, 0))
        bxs["tail"].append(tap_sd_m3(c, ni[nm], ni[nm]["s_xs"], ch[net_trk["tail"]], True, -1))
    bxs["da"].append(tap_sd_m3(c, pi["la"], pi["la"]["d_xs"], ch[net_trk["da"]], False, 0))
    bxs["o1"].append(tap_sd_m3(c, pi["lb"], pi["lb"]["d_xs"], ch[net_trk["o1"]], False, 0))
    bxs["o2"].append(tap_sd_m3(c, pi["p2"], pi["p2"]["d_xs"], ch[net_trk["o2"]], False, 0))
    bxs["o2"].append(tap_sd_m3(c, ni["n2"], ni["n2"]["d_xs"], ch[net_trk["o2"]], False, 0))
    bxs["o2b"].append(tap_sd_m3(c, ni["i1n"], ni["i1n"]["d_xs"], ch[net_trk["o2b"]], False, 0))
    bxs["o2b"].append(tap_sd_m3(c, pi["i1p"], pi["i1p"]["d_xs"], ch[net_trk["o2b"]], False, 0))
    bxs["out"].append(tap_sd_m3(c, ni["i2n"], ni["i2n"]["d_xs"], ch[net_trk["out"]], False, 0))
    bxs["out"].append(tap_sd_m3(c, pi["i2p"], pi["i2p"]["d_xs"], ch[net_trk["out"]], False, 0))

    # Sanity check: ensure nets sharing a track (ib/o2b, tail/out, inp/o2) have >= 1.5 um horizontal separation!
    assert max(bxs["ib"]) + 1.5 < min(bxs["o2b"]), (max(bxs["ib"]), min(bxs["o2b"]))
    assert max(bxs["tail"]) + 1.5 < min(bxs["out"]), (max(bxs["tail"]), min(bxs["out"]))

    for net, xs in bxs.items():
        if len(xs) >= 2:
            c.wire("metal2", [(min(xs), ch[net_trk[net]]), (max(xs), ch[net_trk[net]])], 0.22)

    tail, da, o1, o2, o2b = f"{pfx}_tail", f"{pfx}_da", f"{pfx}_o1", f"{pfx}_o2", f"{pfx}_o2b"
    in_mod = "sky130_fd_pr__nfet_01v8" if is_hv else "sky130_fd_pr__nfet_01v8_lvt"
    wl_tot = 16.0 if is_hv else 8.0
    p2_tot = 32.0 if is_hv else 16.0
    wl_nf  = 2 if is_hv else 1
    p2_nf  = 4 if is_hv else 2
    spice_lines.extend([
        f"X{pfx}_bd {ib} {ib} vss vss sky130_fd_pr__nfet_01v8 w=4.0 l=2.0 nf=2",
        f"X{pfx}_t  {tail} {ib} vss vss sky130_fd_pr__nfet_01v8 w=4.0 l=2.0 nf=2",
        f"X{pfx}_a1 {da} {inn} {tail} vss {in_mod} w=8.0 l=2.0 nf=2",
        f"X{pfx}_a2 {da} {inn} {tail} vss {in_mod} w=8.0 l=2.0 nf=2",
        f"X{pfx}_b1 {o1} {inp} {tail} vss {in_mod} w=8.0 l=2.0 nf=2",
        f"X{pfx}_b2 {o1} {inp} {tail} vss {in_mod} w=8.0 l=2.0 nf=2",
        f"X{pfx}_la {da} {da} vdd vdd sky130_fd_pr__pfet_01v8_lvt w={wl_tot} l=8.0 nf={wl_nf}",
        f"X{pfx}_lb {o1} {da} vdd vdd sky130_fd_pr__pfet_01v8_lvt w={wl_tot} l=8.0 nf={wl_nf}",
        f"X{pfx}_p2 {o2} {o1} vdd vdd sky130_fd_pr__pfet_01v8_lvt w={p2_tot} l=8.0 nf={p2_nf}",
        f"X{pfx}_n2 {o2} {ib} vss vss sky130_fd_pr__nfet_01v8 w=4.0 l=2.0 nf=2",
        f"X{pfx}_i1p {o2b} {o2} vdd vdd sky130_fd_pr__pfet_01v8 w=2.0 l=0.15 nf=1",
        f"X{pfx}_i1n {o2b} {o2} vss vss sky130_fd_pr__nfet_01v8 w=1.0 l=0.15 nf=1",
        f"X{pfx}_i2p {out} {o2b} vdd vdd sky130_fd_pr__pfet_01v8 w=2.0 l=0.15 nf=1",
        f"X{pfx}_i2n {out} {o2b} vss vss sky130_fd_pr__nfet_01v8 w=1.0 l=0.15 nf=1",
    ])

    return dict(
        x_end=x_end, n_core_end=n_core_end, ch=ch,
        ib_pt=(min(bxs["ib"]), ch[net_trk["ib"]]),
        inp_pt=(grid(0.5 * (min(bxs["inp"]) + max(bxs["inp"]))), ch[net_trk["inp"]]),
        inn_pt=(min(bxs["inn"]), ch[net_trk["inn"]]),
        out_pt=(max(bxs["out"]), ch[net_trk["out"]]),
    )


def build_pll_mon_5g(out: Path, install_dir: Path | None = None) -> dict:
    cell = "pll_mon_5g_pdk"
    w = out / cell
    w.mkdir(parents=True, exist_ok=True)
    bank = PrimBank(w)
    c = Cell()
    spice_lines = [
        "* Compact Low-Profile Physical PLL Monitor Macro (vctrl_window_cmos + phase_window_pdk)",
        "* Cell: pll_mon_5g_pdk v2 (100% Real SKY130A PDK Devices, M5 = 0%, All 21 Perimeter Pins)",
        f".subckt {cell} " + " ".join(EXPECTED_PORTS),
    ]

    # Helpers for gate generation
    def predec_gates(pfx: str, c3: str, c2: str, c1: str, c0: str) -> list[tuple]:
        g = [
            ("INV", f"{pfx}_i0", c0, f"{pfx}_c0b"),
            ("INV", f"{pfx}_i1", c1, f"{pfx}_c1b"),
            ("INV", f"{pfx}_i2", c2, f"{pfx}_c2b"),
            ("INV", f"{pfx}_i3", c3, f"{pfx}_c3b"),
        ]
        for idx, (a, b) in enumerate([
            (f"{pfx}_c1b", f"{pfx}_c0b"), (f"{pfx}_c1b", c0),
            (c1, f"{pfx}_c0b"),           (c1, c0),
        ]):
            g.append(("NAND2", f"{pfx}_ln{idx}", a, b, f"{pfx}_l{idx}b"))
            g.append(("INV",   f"{pfx}_li{idx}", f"{pfx}_l{idx}b", f"{pfx}_l{idx}"))
        for idx, (a, b) in enumerate([
            (f"{pfx}_c3b", f"{pfx}_c2b"), (f"{pfx}_c3b", c2),
            (c3, f"{pfx}_c2b"),           (c3, c2),
        ]):
            g.append(("NAND2", f"{pfx}_hn{idx}", a, b, f"{pfx}_h{idx}b"))
            g.append(("INV",   f"{pfx}_hi{idx}", f"{pfx}_h{idx}b", f"{pfx}_h{idx}"))
        return g

    def mux16_gates(pfx: str, out_net: str, t15_net: str) -> list[tuple]:
        g = []
        for k in range(16):
            hi_i, lo_j = k >> 2, k & 3
            t_net = t15_net if k == 15 else f"{pfx}_t{k}"
            g.append(("NAND2", f"{pfx}_dn{k}", f"{pfx}_h{hi_i}", f"{pfx}_l{lo_j}", f"{pfx}_sb{k}"))
            g.append(("INV",   f"{pfx}_di{k}", f"{pfx}_sb{k}", f"{pfx}_s{k}"))
            g.append(("TGATE", f"{pfx}_tg{k}", t_net, out_net, f"{pfx}_s{k}", f"{pfx}_sb{k}"))
        return g

    # Fixed planar East vertical M4 corridor X positions (strictly East of mux_lo/mux_hi/Band3 x_end!)
    X_LO_T0_M4  = 111.80  # lo_t0 from Strip 0 -> Band 2 lo_r0
    X_VHI_M4    = 112.62  # vhi  from Band 1 -> Band 3 Xh.inn (innermost -> lowest horiz y!)
    X_HT15_M4   = 113.44  # hi_t15 from Strip 1 -> Band 3 Xs.D (middle -> middle horiz y!)
    X_VLO_M4    = 114.26  # vlo  from Band 0 -> Band 3 Xl.inp (outermost -> highest horiz y!)
    X_ILO_M4    = 115.08  # ilo  from Strip 0 -> North analog perimeter!
    X_VDD_SPINE = 116.85  # Wide 0.70 um M3 VDD spine (>= 0.35 um clear of x_e_m3_1 via3 M3 pad!)
    X_EAST_PIN  = 117.75  # Clean East digital output perimeter (late, lo, hi)
    X_WEST_PIN  = -2.02   # Clean West digital input perimeter (lo0..3, hi0..3, up, dn, clr_b)
    X_VSS_SPINE = -1.08   # Wide 0.70 um M3 VSS spine (>= 0.34 um clear of WEST_JOG_XS[0] via3 M3 pad!)
    WEST_JOG_XS = [-0.14, 0.68, 1.50, 2.32]  # 4 clean M3 jog lanes @ 0.82 um pitch (0.32 um clear even with 0.50 M3!)

    # =========================================================================
    # STRIP 0 (SOUTH, y = -0.10..1.90) + BAND 0 (predec_lo + mux_lo, y_vss = 2.45)
    # =========================================================================
    r4k_h, r4k_l, r4k_r   = draw_res_0p35_horiz(w, "r0p35_4k_h",  3.07)
    r6k_h, r6k_l, r6k_r   = draw_res_0p35_horiz(w, "r0p35_6k_h",  4.88)
    r16k_h, r16k_l, r16k_r = draw_res_0p35_horiz(w, "r0p35_16k_h", 13.93)

    y_b0_vss = 2.45
    b0_ext = {f"lo{k}": [WEST_JOG_XS[k]] for k in range(4)}
    b0 = build_gate_row(
        c, bank, spice_lines,
        predec_gates("lo", "lo3", "lo2", "lo1", "lo0") + mux16_gates("lo", "vlo", "ilo"),
        x_start=3.10, y_bot=y_b0_vss, flip_y=False, external_taps=b0_ext, gap=0.27, mux_mode=True,
    )
    assert b0["x_end"] < X_LO_T0_M4 - 0.30, f"Band 0 x_end={b0['x_end']} collided with East corridor!"

    def place_horiz_tap_strip(
        rprim: Cell, p_l: tuple[float, float], p_r: tuple[float, float],
        pfx: str, r_l: float, row_info: dict, t15_net: str,
        y_row_a: float, y_row_b: float,
    ) -> tuple[tuple[float, float], tuple[float, float], tuple[float, float, float, float]]:
        """Place 15 horizontal res_high_po_0p35 bars in 2 staggered rows directly aligned to 16 TGATE anchors."""
        anchors = [row_info["tg_anchors"][t15_net if k == 15 else f"{pfx}_t{k}"] for k in range(16)]
        bb = rprim.bbox()
        bar_pts, boxes = [], []
        for k in range(15):
            cx = grid(0.5 * (anchors[k][0] + anchors[k + 1][0]))
            cy = y_row_a if (k % 2 == 0) else y_row_b
            c.include(rprim, dx=cx, dy=cy)
            pl = (grid(cx + p_l[0]), grid(cy + p_l[1]))
            pr = (grid(cx + p_r[0]), grid(cy + p_r[1]))
            bar_pts.append((pl, pr))
            boxes.append((grid(cx + bb[0]), grid(cy + bb[1]), grid(cx + bb[2]), grid(cy + bb[3])))
            na = f"{pfx}_t{k}"
            nb = t15_net if k == 14 else f"{pfx}_t{k+1}"
            spice_lines.append(f"X{pfx}_rs{k+1} {nb} {na} vss {RES_MODEL} l={r_l}")

        for k in range(16):
            ax, ay = anchors[k]
            if k == 0:
                pt = bar_pts[0][0]
                c.wire("metal1", [pt, (ax, pt[1])], 0.24)
                c.via1(ax, pt[1]); c.via2(ax, pt[1]); via3(c, ax, pt[1])
                via3(c, ax, ay)
                c.wire("metal4", [(ax, pt[1]), (ax, ay)], 0.36)
                t0_pt = (ax, pt[1])
            elif k == 15:
                pt = bar_pts[14][1]
                c.wire("metal1", [pt, (ax, pt[1])], 0.24)
                c.via1(ax, pt[1]); c.via2(ax, pt[1]); via3(c, ax, pt[1])
                via3(c, ax, ay)
                c.wire("metal4", [(ax, pt[1]), (ax, ay)], 0.36)
                t15_pt = (ax, pt[1])
            else:
                pa = bar_pts[k - 1][1]
                pb = bar_pts[k][0]
                c.wire("metal1", [pa, (ax, pa[1]), (ax, pb[1]), pb], 0.24)
                y_v = y_row_b if (k % 2 == 1) else y_row_a
                c.via1(ax, y_v); c.via2(ax, y_v); via3(c, ax, y_v)
                via3(c, ax, ay)
                c.wire("metal4", [(ax, y_v), (ax, ay)], 0.36)

        rpm_box = (
            grid(min(b[0] for b in boxes) - 0.35), grid(min(b[1] for b in boxes) - 0.35),
            grid(max(b[2] for b in boxes) + 0.35), grid(max(b[3] for b in boxes) + 0.35),
        )
        return t0_pt, t15_pt, rpm_box

    lo_t0_pt, lo_t15_pt, rpm_lo_tap = place_horiz_tap_strip(
        r4k_h, r4k_l, r4k_r, "lo", 3.07, b0, "ilo", y_row_a=0.65, y_row_b=1.45,
    )

    # =========================================================================
    # BAND 1 (FLIPPED: shares y_vdd = b0["y_vdd"]! predec_hi + mux_hi) + STRIP 1 (15x 6k)
    # =========================================================================
    b1_ext = {f"hi{k}": [WEST_JOG_XS[k]] for k in range(4)}
    b1 = build_gate_row(
        c, bank, spice_lines,
        predec_gates("hi", "hi3", "hi2", "hi1", "hi0") + mux16_gates("hi", "vhi", "hi_t15"),
        x_start=3.10, y_bot=b0["y_vdd"], flip_y=True, external_taps=b1_ext, gap=0.27, mux_mode=True,
    )

    y_s1_a = grid(b1["y_vss"] + 1.00)
    y_s1_b = grid(y_s1_a + 0.80)
    hi_t0_pt, hi_t15_pt, rpm_hi_tap = place_horiz_tap_strip(
        r6k_h, r6k_l, r6k_r, "hi", 4.88, b1, "hi_t15", y_row_a=y_s1_a, y_row_b=y_s1_b,
    )

    # =========================================================================
    # BAND 2 (FLIPPED: VDD bottom, VSS top shared with Band 3!):
    #   West: phase_window_pdk (delay inverters pw_d1..pw_d6 at East end right next to 3x2 MIM1!)
    #   Mid : 3x2 MIM1 cap array with 100% mathematically planar river-routed M4 fanout
    #   East: 2x7 horizontal r_16k bank (10x vlo_r0 + 4x vhi_r0)
    # =========================================================================
    pw_gates = [
        ("INV",   "pw_xu",  "up", "pw_upb"),
        ("INV",   "pw_xd",  "dn", "pw_dnb"),
        ("NAND2", "pw_xa",  "up", "pw_dnb", "pw_x1"),
        ("NAND2", "pw_xb",  "pw_upb", "dn", "pw_x2"),
        ("NAND2", "pw_xo",  "pw_x1", "pw_x2", "pw_e"),
        ("NOR2",  "pw_orn", "pw_e", "late", "pw_or_b"),
        ("INV",   "pw_ori", "pw_or_b", "pw_dset"),
        ("INV",   "pw_cb",  "pw_dly", "pw_clkb"),
        ("NOR2",  "pw_me",  "pw_dly", "pw_sen", "pw_men"),
        ("NOR2",  "pw_se",  "pw_clkb", "pw_men", "pw_sen"),
        ("INV",   "pw_meb", "pw_men", "pw_menb"),
        ("NAND2", "pw_mpn", "pw_men", "clr_b", "pw_mpb"),
        ("INV",   "pw_mpi", "pw_mpb", "pw_mp"),
        ("NAND2", "pw_mhn", "pw_menb", "clr_b", "pw_mhb"),
        ("INV",   "pw_mhi", "pw_mhb", "pw_mh"),
        ("INV",   "pw_mr",  "clr_b", "pw_mrst"),
        ("TGATE", "pw_mpg", "pw_dset", "pw_mx", "pw_mp", "pw_mpb"),
        ("TGATE", "pw_mhg", "pw_m",    "pw_mx", "pw_mh", "pw_mhb"),
        ("NFET_RST", "pw_mrx", "pw_mx", "pw_mrst"),
        ("INV",   "pw_mi1", "pw_mx",  "pw_mqb"),
        ("INV",   "pw_mi2", "pw_mqb", "pw_m"),
        ("INV",   "pw_seb", "pw_sen", "pw_senb"),
        ("NAND2", "pw_spn", "pw_sen", "clr_b", "pw_spb"),
        ("INV",   "pw_spi", "pw_spb", "pw_sp"),
        ("NAND2", "pw_shn", "pw_senb", "clr_b", "pw_shb"),
        ("INV",   "pw_shi", "pw_shb", "pw_sh"),
        ("INV",   "pw_sr",  "clr_b", "pw_srst"),
        ("TGATE", "pw_spg", "pw_m", "pw_sx", "pw_sp", "pw_spb"),
        ("TGATE", "pw_shg", "late", "pw_sx", "pw_sh", "pw_shb"),
        ("NFET_RST", "pw_srx", "pw_sx", "pw_srst"),
        ("INV",   "pw_si1", "pw_sx",  "pw_sqb"),
        ("INV",   "pw_si2", "pw_sqb", "late"),
        # Place 6 delay inverters at East end directly facing 3x2 MIM1 -> 6 cap nets extend cleanly East on M2!
        ("INV",   "pw_d1",  "pw_e",  "pw_n1"),
        ("INV",   "pw_d2",  "pw_n1", "pw_n2"),
        ("INV",   "pw_d3",  "pw_n2", "pw_n3"),
        ("INV",   "pw_d4",  "pw_n3", "pw_n4"),
        ("INV",   "pw_d5",  "pw_n4", "pw_n5"),
        ("INV",   "pw_d6",  "pw_n5", "pw_dly"),
    ]
    y_b2_vdd = grid(y_s1_b + 1.25)
    b2 = build_gate_row(
        c, bank, spice_lines, pw_gates,
        x_start=3.10, y_bot=y_b2_vdd, flip_y=True,
        external_taps={"up": [WEST_JOG_XS[0]], "dn": [WEST_JOG_XS[1]], "clr_b": [WEST_JOG_XS[2]]},
        extend_right_nets=["pw_n1", "pw_n2", "pw_n3", "pw_n4", "pw_n5", "pw_dly"],
        gap=0.27, min_height=9.95,
    )
    y_b2_vss = b2["y_vss"]

    # 3x2 MIM1 cap array with ONE continuous M3 VSS plane (0 capm.11 @ 4.00 um pitch!) + planar river router
    mim_pw, pw_m3, pw_m4 = draw_mim(w, "pw_mim_2p2", 2.2, 2.2)
    pw_cap_nets = sorted(["pw_n1", "pw_n2", "pw_n3", "pw_n4", "pw_n5", "pw_dly"], key=lambda n: b2["net_y"][n])
    assert len({b2["net_y"][n] for n in pw_cap_nets}) == 6, "pw_cap_nets shared an M2 track!"
    y_mim_r0 = grid(y_b2_vdd + 2.32)
    y_mim_r1 = grid(y_mim_r0 + 4.40)
    y_targets = [
        grid(y_b2_vdd + 0.58),  # rank 0: c2 (below r0, 0.32 um clear!)
        y_mim_r0,               # rank 1: c1 (direct West entry)
        grid(y_b2_vdd + 4.05),  # rank 2: c3 (center gap lower, 0.31 um clear!)
        grid(y_b2_vdd + 4.98),  # rank 3: c5 (center gap upper, 0.32 um clear!)
        y_mim_r1,               # rank 4: c4 (direct West entry)
        grid(y_b2_vdd + 8.45),  # rank 5: c6 (above r1, 0.31 um clear!)
    ]
    down_ranks = [r for r in range(6) if y_targets[r] <= b2["net_y"][pw_cap_nets[r]]]
    up_ranks   = [r for r in range(5, -1, -1) if y_targets[r] > b2["net_y"][pw_cap_nets[r]]]
    x_fan_0 = grid(b2["x_end"] - 0.05)
    x_turn_for_rank: dict[int, float] = {}
    col_used_ys: dict[int, list[float]] = {}
    # Assign up_ranks BEFORE down_ranks so rank 3 turns earlier (goes UP to +4.98, 0.34 um above rank 2 via3!)
    for seq in (up_ranks, down_ranks):
        col = 0
        for r in seq:
            yr = b2["net_y"][pw_cap_nets[r]]
            # Ensure >= 0.82 um vertical via3 M4 separation if sharing an X column with opposite direction!
            while any(abs(yr - yu) < 0.82 for yu in col_used_ys.get(col, [])):
                col += 1
            x_turn_for_rank[r] = grid(x_fan_0 + col * 0.84)
            col_used_ys.setdefault(col, []).append(yr)
            col += 1
    x_turn_max = max(x_turn_for_rank.values())
    mim_x_pitch = 4.00  # Joined M3 plane -> 0 capm.11! M4 gap = 0.355 >= 0.30!
    # Clear col 0 mimcap (-1.10) by >= 1.40 um (>= 1.34 capm.11) from x_turn_max via3 M3 pad (+0.25)!
    x_mim_c0 = grid(x_turn_max + 2.75)
    mim_targets = [
        ((grid(x_mim_c0 + 1 * mim_x_pitch), y_mim_r0), y_targets[0]),
        ((grid(x_mim_c0 + 0 * mim_x_pitch), y_mim_r0), y_targets[1]),
        ((grid(x_mim_c0 + 2 * mim_x_pitch), y_mim_r0), y_targets[2]),
        ((grid(x_mim_c0 + 1 * mim_x_pitch), y_mim_r1), y_targets[3]),
        ((grid(x_mim_c0 + 0 * mim_x_pitch), y_mim_r1), y_targets[4]),
        ((grid(x_mim_c0 + 2 * mim_x_pitch), y_mim_r1), y_targets[5]),
    ]
    # Continuous shared M3 VSS plane across all 6 MIM1 bottom plates -> ZERO inter-column capm.11!
    c.rect(
        "metal3",
        grid(x_mim_c0 - 1.30), grid(y_mim_r0 - 1.30),
        grid(x_mim_c0 + 2 * mim_x_pitch + 2.76), grid(y_mim_r1 + 1.30),
    )
    for r, cnet in enumerate(pw_cap_nets):
        (cx_m, cy_m), y_lane = mim_targets[r]
        c.include(mim_pw, dx=cx_m, dy=cy_m)
        m3p = (grid(cx_m + pw_m3[0]), grid(cy_m + pw_m3[1]))
        m4p = (grid(cx_m + pw_m4[0]), grid(cy_m + pw_m4[1]))
        c.wire("metal3", [m3p, (m3p[0], y_b2_vss)], 0.44)
        c.via2(m3p[0], y_b2_vss); c.via1(m3p[0], y_b2_vss)
        y_src = b2["net_y"][cnet]
        x_end_m2 = max(b2["bus_xs"][cnet])
        x_t = x_turn_for_rank[r]
        c.wire("metal2", [(x_end_m2, y_src), (x_t, y_src)], 0.22)
        c.via2(x_t, y_src); via3(c, x_t, y_src)
        if 0 < abs(y_lane - y_src) < 0.75:
            # Flush 0.50 um vertical bridge across via3 M4 pad -> zero met4.2 U-notch!
            c.rect("metal4", grid(x_t - 0.25), grid(min(y_src - 0.25, y_lane - 0.18)),
                   grid(x_t + 0.25), grid(max(y_src + 0.25, y_lane + 0.18)))
            c.wire("metal4", [(x_t, y_lane), (m4p[0], y_lane), m4p], 0.36)
        else:
            c.wire("metal4", [(x_t, y_src), (x_t, y_lane), (m4p[0], y_lane), m4p], 0.36)
        spice_lines.append(f"Xpw_c{r+1} {cnet} vss {MIM_MODEL} w=2.2 l=2.2")

    # 2x7 Horizontal r_16k Bank (Col 0: j=0..3 vhi_r0[0..3], j=6..4 lo_r0[0..2]; Col 1: j=6..0 lo_r0[3..9])
    # r16k uses only poly/M1 (bottom of stack); pt_ht0_src exits on RIGHT end of hi_r0[3] (~x=91), miles from MIM1 M3/M4!
    r16_bb = r16k_h.bbox()
    r16_w = grid(r16_bb[2] - r16_bb[0])
    x_r16_c0 = grid(x_mim_c0 + 2 * mim_x_pitch + 0.50 - r16_bb[0])
    x_r16_c1 = grid(x_r16_c0 + r16_w + 0.68)
    assert x_r16_c1 + r16k_r[0] < X_LO_T0_M4 - 0.80, f"pt_lt0_src={x_r16_c1 + r16k_r[0]} too close to X_LO_T0_M4={X_LO_T0_M4}!"
    y_r16_0 = grid(y_b2_vdd + 1.40)
    y_r16_p = 1.10
    ys_r16 = [grid(y_r16_0 + j * y_r16_p) for j in range(7)]
    r16_boxes = []

    def place_r16(cx: float, cy: float) -> tuple[tuple[float, float], tuple[float, float]]:
        c.include(r16k_h, dx=cx, dy=cy)
        r16_boxes.append((grid(cx + r16_bb[0]), grid(cy + r16_bb[1]), grid(cx + r16_bb[2]), grid(cy + r16_bb[3])))
        return (grid(cx + r16k_l[0]), cy), (grid(cx + r16k_r[0]), cy)

    # vhi_r0[0..3] in Col 0 rows 0..3 (start bar 0 RIGHT -> VDD, snake L/R/L -> exit bar 3 RIGHT to pt_ht0_src!)
    hi_r0_pts = [place_r16(x_r16_c0, ys_r16[j]) for j in range(4)]
    c.wire("metal1", [hi_r0_pts[0][1], (hi_r0_pts[0][1][0], y_b2_vdd)], 0.28)
    for k in range(3):
        side = 0 if (k % 2 == 0) else 1
        c.wire("metal1", [hi_r0_pts[k][side], hi_r0_pts[k + 1][side]], 0.24)
    for k in range(4):
        na = "vdd" if k == 0 else f"hi_r0_{k}"
        nb = "hi_t0" if k == 3 else f"hi_r0_{k+1}"
        spice_lines.append(f"Xhi_r0_{k} {na} {nb} vss {RES_MODEL} l=13.93")
    # Route hi_t0 from hi_r0[3] RIGHT (~x=91, totally clear of MIM1!) -> down to y_s1_b + 0.80 -> left to hi_t0_pt!
    pt_ht0_src = hi_r0_pts[3][1]
    c.via1(*pt_ht0_src); c.via2(*pt_ht0_src); via3(c, *pt_ht0_src)
    y_ht0_bus = grid(y_s1_b + 0.80)
    c.wire("metal4", [pt_ht0_src, (pt_ht0_src[0], y_ht0_bus), (hi_t0_pt[0], y_ht0_bus), hi_t0_pt], 0.36)

    # lo_r0[0..2] in Col 0 rows 6,5,4 + lo_r0[3..9] in Col 1 rows 6,5,4,3,2,1,0
    lo_r0_pts = [place_r16(x_r16_c0, ys_r16[j]) for j in (6, 5, 4)]
    lo_r0_pts += [place_r16(x_r16_c1, ys_r16[j]) for j in (6, 5, 4, 3, 2, 1, 0)]
    c.wire("metal1", [lo_r0_pts[0][0], (lo_r0_pts[0][0][0], y_b2_vss)], 0.28)  # bar 0 left -> VSS
    c.wire("metal1", [lo_r0_pts[0][1], lo_r0_pts[1][1]], 0.24)  # 0-1 right
    c.wire("metal1", [lo_r0_pts[1][0], lo_r0_pts[2][0]], 0.24)  # 1-2 left
    # Bridge bar 2 right (Col 0 j=4) -> bar 3 left (Col 1 j=6) cleanly up the middle of the gap!
    x_gap_mid = grid(0.5 * (lo_r0_pts[2][1][0] + lo_r0_pts[3][0][0]))
    c.wire("metal1", [lo_r0_pts[2][1], (x_gap_mid, lo_r0_pts[2][1][1]), (x_gap_mid, lo_r0_pts[3][0][1]), lo_r0_pts[3][0]], 0.24)
    for k in range(3, 9):
        side = 1 if (k % 2 == 1) else 0  # 3-4 R, 4-5 L, 5-6 R, 6-7 L, 7-8 R, 8-9 L
        c.wire("metal1", [lo_r0_pts[k][side], lo_r0_pts[k + 1][side]], 0.24)
    for k in range(10):
        na = "vss" if k == 0 else f"lo_r0_{k}"
        nb = "lo_t0" if k == 9 else f"lo_r0_{k+1}"
        spice_lines.append(f"Xlo_r0_{k} {nb} {na} vss {RES_MODEL} l=13.93")
    # Route lo_t0: bar 9 RIGHT -> X_LO_T0_M4 -> down to y = -0.10 (0.32 um below Strip 0 via3s!) -> left to lo_t0_pt!
    pt_lt0_src = lo_r0_pts[9][1]
    c.via1(*pt_lt0_src); c.via2(*pt_lt0_src); via3(c, *pt_lt0_src)
    y_lt0_bot = -0.10
    c.wire("metal4", [pt_lt0_src, (X_LO_T0_M4, pt_lt0_src[1]), (X_LO_T0_M4, y_lt0_bot), (lo_t0_pt[0], y_lt0_bot), lo_t0_pt], 0.36)

    rpm_r0 = (
        grid(min(b[0] for b in r16_boxes) - 0.35), grid(min(b[1] for b in r16_boxes) - 0.35),
        grid(max(b[2] for b in r16_boxes) + 0.35), grid(max(b[3] for b in r16_boxes) + 0.35),
    )

    # =========================================================================
    # BAND 3 (NORTH ANALOG BAY, SHARES y_b3_vss = y_b2_vss!, H = 15.10 um, wf=8um PMOS -> LU.3 = 0!):
    #   West : Xh (serdes_cmp_hv, ABBA diff-pair, W~70.1) + Xd/Xs mirror tucked in Xh's open NMOS pocket!
    #   East : Xl (serdes_cmp LVT, ABBA diff-pair, W~37.0)
    # =========================================================================
    y_b3_vss = y_b2_vss
    y_b3_vdd = grid(y_b3_vss + 15.10)
    cmp_h = build_cmp_block_v2(c, bank, spice_lines, "ch", "z", "vhi", "hi", "ibh", True,  0.60, y_b3_vss, y_b3_vdd)
    cmp_l = build_cmp_block_v2(c, bank, spice_lines, "cl", "vlo", "z", "lo", "ibl", False, grid(cmp_h["x_end"] + 1.20), y_b3_vss, y_b3_vdd)
    assert cmp_l["x_end"] < X_LO_T0_M4 - 0.30, f"cmp_l x_end={cmp_l['x_end']} collided with East corridor!"

    # Matched Xd/Xs (4/4 nf=2) mirror cleanly nestled in Xh's open NMOS bay (x = 41..69, y = y_b3_vss..+3.5)!
    m_vhi = bank.mos("n", 4.0, 4.0, 2)
    x_xd = grid(cmp_h["n_core_end"] + 2.50 + m_vhi["half_w"])
    x_xs = grid(x_xd + m_vhi["width"] + 0.50)
    assert x_xs + m_vhi["half_w"] < cmp_h["x_end"] - 2.60, "Xd/Xs collided with Xh output inverters!"
    i_xd = include_mos_aligned(c, m_vhi, x_xd, y_b3_vss, False)
    i_xs = include_mos_aligned(c, m_vhi, x_xs, y_b3_vss, False)
    tie_sd_rail(c, i_xd, i_xd["s_xs"])
    tie_sd_rail(c, i_xs, i_xs["s_xs"])
    y_ihi = grid(y_b3_vss + 2.85)
    gx_xd = tap_g_m1(c, i_xd, y_ihi)
    gx_xs = tap_g_m1(c, i_xs, y_ihi)
    xd_d  = tap_sd_m3(c, i_xd, i_xd["d_xs"], y_ihi, False, 0)
    c.wire("metal2", [(min(gx_xd, xd_d), y_ihi), (max(gx_xs, xd_d), y_ihi)], 0.24)
    y_ht15_tap = grid(y_ihi + 0.56)
    xs_d = tap_sd_m3(c, i_xs, i_xs["d_xs"], y_ht15_tap, False, 0)
    spice_lines.append("Xhi_d ihi ihi vss vss sky130_fd_pr__nfet_01v8 w=4.0 l=4.0 nf=2")
    spice_lines.append("Xhi_s hi_t15 ihi vss vss sky130_fd_pr__nfet_01v8 w=4.0 l=4.0 nf=2")

    # =========================================================================
    # PLANAR INTER-BAND M4 BUSES (East Corridor -> Band 3, strictly ordered by dest X!)
    #   vhi (X_VHI_M4 -> lowest y_bus -> Xh.inn West)
    #   hi_t15 (X_HT15_M4 -> mid y_bus -> Xs.D Mid)
    #   vlo (X_VLO_M4 -> top y_bus -> Xl.inp East)
    # =========================================================================
    y_vhi_bus  = grid(y_b3_vss + 0.72)
    y_ht15_bus = grid(y_b3_vss + 1.56)
    y_vlo_bus  = grid(y_b3_vss + 2.40)

    # Hop vhi (from Band 1 TGATE M3 end) under X_LO_T0_M4 on M3 -> rise on X_VHI_M4!
    x_vhi_end, y_vhi_b1 = b1["mux_out_end"]
    c.wire("metal3", [(x_vhi_end, y_vhi_b1), (X_VHI_M4, y_vhi_b1)], 0.34)
    via3(c, X_VHI_M4, y_vhi_b1)
    c.via2(*cmp_h["inn_pt"]);   via3(c, *cmp_h["inn_pt"])
    c.wire("metal4", [(X_VHI_M4, y_vhi_b1), (X_VHI_M4, y_vhi_bus), (cmp_h["inn_pt"][0], y_vhi_bus), cmp_h["inn_pt"]], 0.36)

    # Route hi_t15 under X_LO_T0_M4 & X_VHI_M4 on M3 (ZERO M4 crossing!), then rise on X_HT15_M4 -> Xs.D!
    c.wire("metal3", [hi_t15_pt, (X_HT15_M4, hi_t15_pt[1])], 0.34)
    via3(c, X_HT15_M4, hi_t15_pt[1])
    via3(c, xs_d, y_ht15_tap)
    c.wire("metal4", [(X_HT15_M4, hi_t15_pt[1]), (X_HT15_M4, y_ht15_bus), (xs_d, y_ht15_bus), (xs_d, y_ht15_tap)], 0.36)

    # Hop vlo (from Band 0 TGATE M3 end) under X_LO_T0_M4..X_HT15_M4 on M3 -> rise on X_VLO_M4!
    x_vlo_end, y_vlo_b0 = b0["mux_out_end"]
    c.wire("metal3", [(x_vlo_end, y_vlo_b0), (X_VLO_M4, y_vlo_b0)], 0.34)
    via3(c, X_VLO_M4, y_vlo_b0)
    c.via2(*cmp_l["inp_pt"]);   via3(c, *cmp_l["inp_pt"])
    c.wire("metal4", [(X_VLO_M4, y_vlo_b0), (X_VLO_M4, y_vlo_bus), (cmp_l["inp_pt"][0], y_vlo_bus), cmp_l["inp_pt"]], 0.36)

    # =========================================================================
    # POWER RAILS, NWELLS & WIDE 0.80 um M3 PERIMETER POWER SPINES
    # =========================================================================
    # Shared rails:
    #   VSS: y_b0_vss (Band 0), b1["y_vss"] (Band 1), y_b2_vss (= y_b3_vss, shared Band 2 & Band 3!)
    #   VDD: b0["y_vdd"] (= b1["y_vdd"], shared Band 0 & Band 1!), y_b2_vdd (Band 2), y_b3_vdd (Band 3)
    vss_ys = [y_b0_vss, b1["y_vss"], y_b2_vss]
    vdd_ys = [b0["y_vdd"], y_b2_vdd, y_b3_vdd]

    for yv in vss_ys:
        wire_rail(c, X_VSS_SPINE, X_LO_T0_M4 - 0.50, yv, is_nwell=False)
    for yv in vdd_ys:
        if yv == y_b2_vdd:
            wire_rail(c, 3.00, b2["x_end"] + 0.40, yv, is_nwell=True)
            c.wire("metal1", [(b2["x_end"] + 0.40, yv), (X_VDD_SPINE, yv)], 0.48)
            c.rect("nwell", 2.50, grid(yv - 0.50), grid(b2["x_end"] + 0.90), grid(yv + 2.85))
        elif yv == b0["y_vdd"]:
            wire_rail(c, 3.00, X_VDD_SPINE, yv, is_nwell=True)
            c.rect("nwell", 2.50, grid(yv - 2.85), grid(X_VDD_SPINE + 0.45), grid(yv + 2.85))
        else:  # y_b3_vdd (Band 3: wf = 8.0 um PMOS -> N-well height 9.2 um, LU.3 <= 8.5 um << 15 um!)
            wire_rail(c, 0.40, X_VDD_SPINE, yv, is_nwell=True)
            c.rect("nwell", -0.10, grid(yv - 9.20), grid(X_VDD_SPINE + 0.45), grid(yv + 0.50))

    # Wide 0.70 um M3 perimeter spines (VSS West, VDD East)
    c.wire("metal3", [(X_VSS_SPINE, vss_ys[0]), (X_VSS_SPINE, vss_ys[-1])], 0.70)
    for yv in vss_ys:
        c.via1(X_VSS_SPINE, yv); c.via2(X_VSS_SPINE, yv)
    c.wire("metal3", [(X_VDD_SPINE, vdd_ys[0]), (X_VDD_SPINE, vdd_ys[-1])], 0.70)
    for yv in vdd_ys:
        c.via1(X_VDD_SPINE, yv); c.via2(X_VDD_SPINE, yv)

    # =========================================================================
    # ALL 21 CLEAN OUTER PERIMETER PINS (ZERO BURIED INTERIOR PINS!)
    # =========================================================================
    y_z_m3      = grid(y_b3_vdd + 0.62)   # Horizontal M3 bridge connecting Xh.inp <-> Xl.inn
    y_hi_m3     = grid(y_b3_vdd + 1.40)   # Horizontal M3 exit for Xh.out -> East perimeter (0.35 um clear of y_z_m3 via3!)
    y_north_pin = grid(y_b3_vdd + 1.45)   # Clean North analog perimeter (ibh, ihi, z, ibl, ilo)

    # 1) WEST PERIMETER (11 digital inputs on metal4 at X_WEST_PIN, exact ascending order & 2.0 um pitch!)
    west_groups = [
        [(f"lo{k}", b0, grid(y_b0_vss + 1.80 + k * 2.00)) for k in range(4)],
        [(f"hi{k}", b1, grid(b0["y_vdd"] + 1.80 + k * 2.00)) for k in range(4)],
        [("up", b2, grid(y_b2_vdd + 2.00)), ("dn", b2, grid(y_b2_vdd + 4.00)), ("clr_b", b2, grid(y_b2_vdd + 6.00))],
    ]
    for grp in west_groups:
        for idx, (pname, row_i, y_pin) in enumerate(grp):
            y_src = row_i["net_y"][pname]
            x_jog = WEST_JOG_XS[idx]
            c.via2(x_jog, y_src)
            if abs(y_pin - y_src) > 1e-4:
                w_m3 = 0.50 if abs(y_pin - y_src) < 0.80 else 0.30
                c.wire("metal3", [(x_jog, y_src), (x_jog, y_pin)], w_m3)
            via3(c, x_jog, y_pin)
            c.wire("metal4", [(x_jog, y_pin), (X_WEST_PIN, y_pin)], 0.36)
            c.pad("metal4", X_WEST_PIN, y_pin, 0.52)
            c.port(pname, "metal4", X_WEST_PIN, y_pin)

    # 2) NORTH PERIMETER (All 5 analog inputs/biases on metal4 at y_north_pin, >= 10 um pitch!)
    for pt in (cmp_h["inp_pt"], cmp_l["inn_pt"]):
        c.via2(*pt); via3(c, *pt)
        c.wire("metal4", [pt, (pt[0], y_z_m3)], 0.36)
        via3(c, pt[0], y_z_m3)
    c.wire("metal3", [(cmp_h["inp_pt"][0], y_z_m3), (cmp_l["inn_pt"][0], y_z_m3)], 0.36)
    x_z_pin = grid(0.5 * (cmp_h["inp_pt"][0] + cmp_l["inn_pt"][0]))
    via3(c, x_z_pin, y_z_m3)
    c.wire("metal4", [(x_z_pin, y_z_m3), (x_z_pin, y_north_pin)], 0.36)
    c.pad("metal4", x_z_pin, y_north_pin, 0.52)
    c.port("z", "metal4", x_z_pin, y_north_pin)

    for pname, pt in (("ibh", cmp_h["ib_pt"]), ("ihi", (gx_xd, y_ihi)), ("ibl", cmp_l["ib_pt"])):
        c.via2(*pt); via3(c, *pt)
        c.wire("metal4", [pt, (pt[0], y_north_pin)], 0.36)
        c.pad("metal4", pt[0], y_north_pin, 0.52)
        c.port(pname, "metal4", pt[0], y_north_pin)

    #   ilo: hop under X_LO_T0_M4..X_VLO_M4 on M3 at y=0.65 (ZERO M4 crossing!), then rise on X_ILO_M4!
    c.wire("metal3", [lo_t15_pt, (X_ILO_M4, lo_t15_pt[1])], 0.34)
    via3(c, X_ILO_M4, lo_t15_pt[1])
    c.wire("metal4", [(X_ILO_M4, lo_t15_pt[1]), (X_ILO_M4, y_north_pin)], 0.36)
    c.pad("metal4", X_ILO_M4, y_north_pin, 0.52)
    c.port("ilo", "metal4", X_ILO_M4, y_north_pin)

    # 3) EAST PERIMETER (All 3 digital outputs on metal4 at X_EAST_PIN, spaced >= 5 um apart!)
    #   x_e_m3_1 sits at X_ILO_M4 + 0.80 -> >= 0.30 um clear of X_ILO_M4 M4 AND >= 0.37 um clear of X_VDD_SPINE M3!
    x_late_src = max(b2["bus_xs"]["late"])
    y_late_src = b2["net_y"]["late"]
    y_late_out = grid(y_b2_vss - 0.65)  # strictly above MIM1 k=5 lane & above r16k top!
    x_e_m3_0 = grid(X_LO_T0_M4 - 0.80)
    x_e_m3_1 = grid(X_ILO_M4 + 0.80)
    assert X_VDD_SPINE - 0.35 - (x_e_m3_1 + 0.25) >= 0.32, "x_e_m3_1 too close to X_VDD_SPINE!"
    c.via2(x_late_src, y_late_src); via3(c, x_late_src, y_late_src)
    c.wire("metal4", [(x_late_src, y_late_src), (x_late_src, y_late_out), (x_e_m3_0, y_late_out)], 0.36)
    via3(c, x_e_m3_0, y_late_out)
    c.wire("metal3", [(x_e_m3_0, y_late_out), (x_e_m3_1, y_late_out)], 0.34)
    via3(c, x_e_m3_1, y_late_out)
    c.wire("metal4", [(x_e_m3_1, y_late_out), (X_EAST_PIN, y_late_out)], 0.36)
    c.pad("metal4", X_EAST_PIN, y_late_out, 0.52)
    c.port("late", "metal4", X_EAST_PIN, y_late_out)

    x_lo_s, y_lo_s = cmp_l["out_pt"]
    c.via2(x_lo_s, y_lo_s)
    c.wire("metal3", [(x_lo_s, y_lo_s), (x_e_m3_1, y_lo_s)], 0.34)
    via3(c, x_e_m3_1, y_lo_s)
    c.wire("metal4", [(x_e_m3_1, y_lo_s), (X_EAST_PIN, y_lo_s)], 0.36)
    c.pad("metal4", X_EAST_PIN, y_lo_s, 0.52)
    c.port("lo", "metal4", X_EAST_PIN, y_lo_s)

    x_hi_s, y_hi_s = cmp_h["out_pt"]
    c.via2(x_hi_s, y_hi_s); via3(c, x_hi_s, y_hi_s)
    c.wire("metal4", [(x_hi_s, y_hi_s), (x_hi_s, y_hi_m3)], 0.36)
    via3(c, x_hi_s, y_hi_m3)
    c.wire("metal3", [(x_hi_s, y_hi_m3), (X_EAST_PIN, y_hi_m3)], 0.36)
    via3(c, X_EAST_PIN, y_hi_m3)
    c.pad("metal4", X_EAST_PIN, y_hi_m3, 0.52)
    c.port("hi", "metal4", X_EAST_PIN, y_hi_m3)

    # 4) POWER PINS (Wide 0.70 um M3 perimeter spines at South-West & South-East corners!)
    c.pad("metal3", X_VSS_SPINE, vss_ys[0], 0.76)
    c.pad("metal3", X_VDD_SPINE, vdd_ys[0], 0.76)
    c.port("vss", "metal3", X_VSS_SPINE, vss_ys[0])
    c.port("vdd", "metal3", X_VDD_SPINE, vdd_ys[0])

    lbl_by_name = {nm: (ly, px, py, nm) for ly, px, py, nm in c.labels}
    c.labels = [lbl_by_name[nm] for nm in EXPECTED_PORTS]

    assert "metal5" not in c.rects and "via4" not in c.rects and "mimcap2" not in c.rects, "M5 must be 0%!"

    spice_lines.append(f".ends {cell}")
    ref_path = w / f"{cell}_ref.spice"
    ref_path.write_text("\n".join(spice_lines) + "\n")

    mag_path = w / f"{cell}.mag"
    c.write(mag_path)

    rpm_coords = []
    for b in (rpm_lo_tap, rpm_hi_tap, rpm_r0):
        rpm_coords.extend(str(round(v * 200)) for v in b)
    mag_txt = mag_path.read_text()
    mag_txt = mag_txt.replace("<< end >>", f"<< properties >>\nstring MASKHINTS_RPM {' '.join(rpm_coords)}\n<< end >>")
    mag_path.write_text(mag_txt)

    # 1. Magic full DRC + GDS export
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
    drc_res.need(f"drc {cell}")
    m_tot = re.search(r"^DRC_TOTAL\s+(\d+)", drc_res.log, re.M)
    drc_total = int(m_tot.group(1)) if m_tot else -1
    drc_rules = re.findall(r"^DRC_RULE\s+(.+)", drc_res.log, re.M)

    # 2. Magic LVS + CPEX extraction
    ext_res = run_magic_safe(
        "\n".join([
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

    # 3. Netgen LVS
    lvs_log = w / f"{cell}_lvs.log"
    ng = mu.netgen(w / f"{cell}_lvs.spice", cell, ref_path, lvs_log, w)
    lvs_txt = ng.stdout + (lvs_log.read_text() if lvs_log.exists() else "")
    lvs_match = "Circuits match uniquely" in ng.stdout
    prop_err = "Property errors were found" in ng.stdout
    disc = sorted(set(re.findall(r"disconnected node:\s*(\S+)", lvs_txt, re.I)))
    ports = exported_ports(w / f"{cell}_lvs.spice", cell)
    lvs_ok = lvs_match and not prop_err and not disc and (ports == EXPECTED_PORTS)

    # 4. Render PNG
    subprocess.run([sys.executable, str(PLOT_MAG), str(mag_path), str(w / f"{cell}.png")],
                   cwd=REPO, check=True, capture_output=True)

    c_rd = Cell.read(mag_path)
    bx1, by1, bx2, by2 = c_rd.bbox()
    lvs_spice = (w / f"{cell}_lvs.spice").read_text()
    models = dict(Counter(re.findall(r"^X[^\n]*?\b(sky130_fd_pr__\w+)\b", lvs_spice, re.M)))
    pins = {nm: {"layer": ly, "x_um": round(px, 3), "y_um": round(py, 3)} for ly, px, py, nm in c_rd.labels}

    res = {
        "cell": cell,
        "revision": "v2_low_profile",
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
          f"ports={len(ports)}/{len(EXPECTED_PORTS)} | size={res['size_um']} um (area={res['area_um2']} um^2) | M5=0.0%", flush=True)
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
    res = build_pll_mon_5g(out, args.install_dir)
    sys.exit(0 if res["drc_total"] == 0 and res["lvs_ok"] else 1)


if __name__ == "__main__":
    main()
