#!/usr/bin/env python3
"""Build SKY130A PDK Programmable-Reset Static-Keeper TSPC PFD Layout (pfd_5g_prog_pdk, M5 = 0%).

Implements ``pfd_5g_prog_pdk`` from ``analog/pll/pfd/spice/pfd_sc_prog.spice``:
- 3 compact symmetric CMOS rows (M5 = 0.0%, footprint <= 40 x 30 um, designed for VDD_A):
    Row 0 (bottom): UP half-cell + skew-matched UP/UP_B complementary output driver
    Row 1 (center): Coincidence NAND2 + 3 delay steps + 2->4 decoder + 4:1 TG reset mux
    Row 2 (top):    DN half-cell + skew-matched DN/DN_B driver (exact copy of Row 0 for 0 skew!)
- 100% X-aligned PMOS/NMOS columns across all 3 rows + rail-edge diffusion alignment:
    M1 = supply ties, nf=1 series links & vertical gate taps into channel
    M2 = horizontal channel bus tracks (0.52 um pitch) + local multi-finger D/S straps
    M3 = vertical drain taps (>= 0.90 um center-to-center pitch -> 0 met3.2) + E/W power straps
    M4 = planar inter-row signals (rst_b, clr_b, qu, qd) + Row-1 delay-to-TG flyover (req_b, dt1..3)
- Exact ports: ref fb rst_b dly_sel0 dly_sel1 up up_b dn dn_b vdd vss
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

SCH_SPICE = REPO / "analog/pll/pfd/spice/pfd_sc_prog.spice"
PLOT_MAG = REPO / "verification/layout/plot_mag.py"
EXPECTED_PORTS = ["ref", "fb", "rst_b", "dly_sel0", "dly_sel1", "up", "up_b", "dn", "dn_b", "vdd", "vss"]


def grid(x: float) -> float:
    return round(round(x / 0.005) * 0.005, 3)


def via3(c: Cell, x: float, y: float) -> None:
    c.pad("metal3", x, y, 0.50)
    c.pad("via3",   x, y, 0.32)
    c.pad("metal4", x, y, 0.48)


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


class PrimBank:
    """Cache topc=1, botc=0 MOSFET primitives with redundant per-device nwell stripped."""
    def __init__(self, work: Path):
        self.work = work
        self.cache: dict[tuple, dict] = {}

    def mos(self, is_p: bool, w_tot: float, l: float, nf: int) -> dict:
        wf = round(w_tot / nf, 4)
        assert abs(wf * nf - w_tot) < 1e-6 and abs(round(wf / 0.005) * 0.005 - wf) < 1e-6, (w_tot, nf, wf)
        key = (is_p, wf, l, nf)
        if key not in self.cache:
            model = "sky130_fd_pr__pfet_01v8" if is_p else "sky130_fd_pr__nfet_01v8"
            tag = f"{'p' if is_p else 'n'}_{int(round(wf*1000))}_{int(round(l*100))}_f{nf}"
            p = pdk_device(self.work, tag, model, dict(w=wf, l=l, nf=nf, conn_gates=1, guard=0, topc=1, botc=0))
            p.rects.pop("checkpaint", None)
            p.rects.pop("nwell", None)  # Macro draws continuous clean NWELL bands
            df = "pdiff" if is_p else "ndiff"
            ct = "pdiffc" if is_p else "ndiffc"
            bb = p.bbox()
            diff_y0 = min(r[1] for r in p.rects[df])
            diff_y1 = max(r[3] for r in p.rects[df])
            ct_y0 = min(r[1] for r in p.rects[ct])
            ct_y1 = max(r[3] for r in p.rects[ct])
            self.cache[key] = dict(
                cell=p, is_p=is_p, nf=nf, wf=wf, bb=bb,
                half_w=max(-bb[0], bb[2]),
                diff_y0=diff_y0, diff_y1=diff_y1,
                ct_y0=ct_y0, ct_y1=ct_y1,
            )
        return self.cache[key]


def include_mos_aligned(
    c: Cell,
    meta: dict,
    dx: float,
    y_rail: float,
    mirror_y: bool,
    rail_gap: float = 0.56,
) -> dict:
    """Place MOSFET so its rail-facing diffusion edge sits cleanly at `rail_gap` from `y_rail`."""
    p = meta["cell"]
    is_p = meta["is_p"]
    if not mirror_y:
        # Normal: botc=0 (diff_y0) faces DOWN toward y_rail, gate faces UP into channel!
        dy = grid(y_rail + rail_gap - meta["diff_y0"])
        sd_y_lo = grid(dy + meta["ct_y0"])
        sd_y_hi = grid(dy + meta["ct_y1"])
        ch_dir = +1
    else:
        # Mirrored: botc=0 (-diff_y0) faces UP toward y_rail, gate faces DOWN into channel!
        dy = grid(y_rail - rail_gap + meta["diff_y0"])
        sd_y_lo = grid(dy - meta["ct_y1"])
        sd_y_hi = grid(dy - meta["ct_y0"])
        ch_dir = -1

    c.include(p, dx=dx, dy=dy, mirror_y=mirror_y)
    cut = "pdiffc" if is_p else "ndiffc"
    sds = sorted({grid((r[0] + r[2]) / 2.0 + dx) for r in p.rects[cut]})
    g_pts = sorted(
        (grid(dx + x), grid(dy - y if mirror_y else dy + y))
        for _, x, y, lbl in p.labels if lbl.startswith("G")
    )
    sd_yc = grid(0.5 * (sd_y_lo + sd_y_hi))
    # For nf>=2 (wf>=0.95), S/D M1 bar spans >=0.94 um -> separate channel-side & rail-side M2 straps by 0.54 um!
    if meta["nf"] >= 2 and meta["wf"] >= 0.95:
        y_sd_ch = grid(sd_yc + ch_dir * 0.27)
        y_sd_rl = grid(sd_yc - ch_dir * 0.27)
    else:
        y_sd_ch = sd_yc
        y_sd_rl = sd_yc

    return dict(
        dx=dx, dy=dy, nf=meta["nf"], sds=sds, d_xs=sds[::2], s_xs=sds[1::2],
        g_pts=g_pts, x0=grid(dx + meta["bb"][0]), x1=grid(dx + meta["bb"][2]),
        sd_yc=sd_yc, y_sd_ch=y_sd_ch, y_sd_rl=y_sd_rl, y_rail=y_rail, ch_dir=ch_dir,
    )


def place_columns(
    c: Cell,
    bank: PrimBank,
    cols: list[tuple[tuple | None, tuple | None]],
    x_start: float,
    y_rail_p: float,
    y_rail_n: float,
    mirror_p: bool,
    mirror_n: bool,
    gap: float = 0.36,
    custom_gaps: dict[int, float] | None = None,
) -> tuple[dict[str, dict], dict[str, dict], float]:
    """Place vertical columns of (optional PMOS, optional NMOS) sharing identical X center."""
    pi, ni = {}, {}
    cur = x_start
    for idx, (pspec, nspec) in enumerate(cols):
        pm = bank.mos(True, *pspec[1:]) if pspec else None
        nm = bank.mos(False, *nspec[1:]) if nspec else None
        half_w = max(pm["half_w"] if pm else 0.0, nm["half_w"] if nm else 0.0)
        dx = grid(cur + half_w)
        if pspec:
            pi[pspec[0]] = include_mos_aligned(c, pm, dx, y_rail_p, mirror_p)
        if nspec:
            ni[nspec[0]] = include_mos_aligned(c, nm, dx, y_rail_n, mirror_n)
        g_after = custom_gaps.get(idx, gap) if custom_gaps else gap
        cur = grid(dx + half_w + g_after)
    return pi, ni, cur


def wire_rail(c: Cell, x0: float, x1: float, y: float, is_nwell: bool) -> None:
    dl = "nsubdiff" if is_nwell else "psubdiff"
    cl = "nsubdiffcont" if is_nwell else "psubdiffcont"
    c.rect(dl, grid(x0 - 0.18), grid(y - 0.22), grid(x1 + 0.18), grid(y + 0.22))
    c.rect("locali", grid(x0 - 0.12), grid(y - 0.16), grid(x1 + 0.12), grid(y + 0.16))
    c.wire("metal1", [(x0, y), (x1, y)], 0.44)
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
    """Direct horizontal M1 strap between adjacent nf=1 devices (left.sds[1] -> right.sds[0])."""
    y_m = grid(0.5 * (left_info["sd_yc"] + right_info["sd_yc"]))
    c.wire("metal1", [(left_info["sds"][1], left_info["sd_yc"]),
                      (left_info["sds"][1], y_m),
                      (right_info["sds"][0], y_m),
                      (right_info["sds"][0], right_info["sd_yc"])], 0.20)


def link_series_m2(c: Cell, info_a: dict, xs_a: list[float], info_b: dict, xs_b: list[float]) -> None:
    """Connect multi-finger A.D (y_sd_ch) to adjacent B.S (y_sd_rl) on M2 dropping at xs_a[-1] (0 B.D short!)."""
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
    c: Cell,
    info: dict,
    xs: list[float],
    y_trk: float,
    use_rail_side: bool = False,
    tap_idx: int = 0,
    x_jog: float | None = None,
) -> float:
    ys = info["y_sd_rl"] if use_rail_side else info["y_sd_ch"]
    strap_local_m2(c, xs, ys)
    xt = xs[tap_idx] if x_jog is None else grid(x_jog)
    if x_jog is not None:
        c.wire("metal2", [(xs[tap_idx], ys), (xt, ys)], 0.34)
    c.via2(xt, ys)
    c.via2(xt, y_trk)
    c.wire("metal3", [(xt, ys), (xt, y_trk)], 0.30)
    return xt


def draw_m2_segment(c: Cell, y: float, xs: list[float]) -> None:
    if len(xs) >= 2:
        c.wire("metal2", [(min(xs), y), (max(xs), y)], 0.20)


def build_pfd_5g_prog(out: Path, install_dir: Path | None = None) -> dict:
    cell = "pfd_5g_prog_pdk"
    w = out / cell
    w.mkdir(parents=True, exist_ok=True)
    bank = PrimBank(w)
    c = Cell()

    # =========================================================================
    # 3-ROW COMPACT FLOORPLAN (M5 = 0.0%, <= 40 x 30 um):
    #   Row 0 (y = 0.00 .. 8.95):  UP half-cell + UP/UP_B driver (all wf <= 1.60 um!)
    #     y_vss0 = 0.00, Ch0 = [2.90 .. 6.02] (7 tracks @ 0.52), y_vdd0 = 8.95
    #   Row 1 (y = 8.95 .. 20.55): Center Reset Logic (PMOS wf <= 2.00, NMOS wf <= 1.60)
    #     Ch1 = [12.35 .. 17.74] (12 tracks @ 0.49? Check via2=0.36 -> 0.50 pitch -> 5.50 um:
    #     12.25 .. 17.75! PMOS gate top <= 8.95+3.00 = 11.95 (0.14+ margin!), NMOS gate bot = 20.65-2.60 = 18.05!)
    #     y_vss1 = 20.65
    #   Row 2 (y = 20.65 .. 29.60): DN half-cell + DN/DN_B driver (EXACT COPY of Row 0!)
    #     Ch2 = [23.55 .. 26.67] (7 tracks @ 0.52), y_vdd2 = 29.60
    #   Wait: total height = [-0.22 .. 29.82] = 30.04 um -> shave 0.12 um on Row 0/2 (8.85) -> 29.80 um <= 30.0 um!
    # =========================================================================
    Y_VDD0 = 8.80
    Y_VSS1 = 20.38
    Y_VDD2 = 29.18

    def build_half_row(y_base: float) -> dict:
        y_vss = grid(y_base + 0.00)
        y_vdd = grid(y_base + 8.80)
        ch    = [grid(y_base + 2.86 + k * 0.51) for k in range(7)]  # 2.86 .. 5.92

        left_cols = [
            (None,                        ("mn2",  3.0,  0.15, 2)),
            (("mp1",  2.4,  0.15, 2),     ("mn1",  3.0,  0.15, 2)),
            (("ixp",  0.84, 0.15, 1),     ("ixn",  0.42, 0.15, 1)),
            (("kpx",  0.42, 0.50, 1),     ("knx",  0.42, 0.50, 1)),
            (None,                        ("mn5",  3.2,  0.15, 2)),
            (("mpr",  3.0,  0.15, 2),     ("mn4",  3.2,  0.15, 2)),
            (("mpc",  5.0,  0.15, 4),     ("mn3",  3.2,  0.15, 2)),
            (("iqp",  4.0,  0.15, 4),     ("iqn",  2.0,  0.15, 2)),
            (("kpq",  0.42, 0.50, 1),     ("knq1", 0.42, 0.50, 1)),
            (None,                        ("knq2", 0.42, 0.50, 1)),
            (None,                        ("knq3", 0.42, 0.50, 1)),
        ]
        right_cols = [
            (("a1p", 4.0,  0.15, 4), ("a1n", 2.0, 0.15, 2)),
            (("t1p", 4.0,  0.15, 4), ("t1n", 2.0, 0.15, 2)),
            (("a2p", 8.0,  0.15, 4), ("a2n", 4.0, 0.15, 4)),
            (("b2p", 8.0,  0.15, 4), ("b2n", 4.0, 0.15, 4)),
            (("a3p", 12.0, 0.15, 6), ("a3n", 6.0, 0.15, 4)),
            (("b3p", 12.0, 0.15, 6), ("b3n", 6.0, 0.15, 4)),
        ]

        pi_l, ni_l, x_l_end = place_columns(c, bank, left_cols, 2.25, y_vdd, y_vss, True, False, gap=0.31)
        x_drv0 = grid(x_l_end + 0.36)
        pi_r, ni_r, x_end = place_columns(
            c, bank, right_cols, x_drv0, y_vdd, y_vss, True, False,
            gap=0.31, custom_gaps={0: 0.56, 1: 0.56},
        )
        pi = {**pi_l, **pi_r}
        ni = {**ni_l, **ni_r}

        # Direct supply ties (away from gates on M1)
        for nm in ("mn2", "ixn", "knx", "mn5", "iqn", "a1n", "a2n", "b2n", "a3n", "b3n"):
            tie_sd_rail(c, ni[nm], ni[nm]["s_xs"])
        tie_sd_rail(c, ni["knq3"], [ni["knq3"]["sds"][1]])
        for nm in ("mp1", "ixp", "kpx", "mpr", "mpc", "iqp", "kpq", "a1p", "a2p", "b2p", "a3p", "b3p"):
            tie_sd_rail(c, pi[nm], pi[nm]["s_xs"])

        # Series local links (nf>=2 on M2, nf=1 knq1-knq2-knq3 straight on M1!)
        link_series_m2(c, ni["mn2"], ni["mn2"]["d_xs"], ni["mn1"], ni["mn1"]["s_xs"])
        link_series_m2(c, ni["mn5"], ni["mn5"]["d_xs"], ni["mn4"], ni["mn4"]["s_xs"])
        link_series_m2(c, ni["mn4"], ni["mn4"]["d_xs"], ni["mn3"], ni["mn3"]["s_xs"])
        link_series_nf1_m1(c, ni["knq1"], ni["knq2"])
        link_series_nf1_m1(c, ni["knq2"], ni["knq3"])

        left_nets: dict[int, list[float]] = {k: [] for k in range(7)}
        right_nets: dict[int, list[float]] = {k: [] for k in range(6)}

        # clk (track 0)
        left_nets[0].append(0.18)
        left_nets[0].append(tap_g_m1(c, ni["mn1"], ch[0]))
        left_nets[0].append(tap_g_m1(c, ni["mn3"], ch[0]))
        left_nets[0].append(tap_g_m1(c, pi["mp1"], ch[0]))

        # rst_b (track 1): tap mpr at pick=-1 (dx+0.24) so it clears mn4.G (pick=0, dx-0.24) by 0.48 um on M1!
        left_nets[1].append(0.72)
        left_nets[1].append(tap_g_m1(c, ni["mn5"],  ch[1]))
        left_nets[1].append(tap_g_m1(c, ni["knq3"], ch[1]))
        left_nets[1].append(tap_g_m1(c, pi["mpr"],  ch[1], pick=-1))

        # clr_b (track 2)
        left_nets[2].append(1.62)
        left_nets[2].append(tap_g_m1(c, ni["knq2"], ch[2]))
        left_nets[2].append(tap_g_m1(c, pi["mpc"],  ch[2]))

        # x (track 3): mn1.D & mp1.D share column 1; knx.D & kpx.D share column 3!
        left_nets[3].append(tap_sd_m3(c, ni["mn1"], ni["mn1"]["d_xs"], ch[3], False, 0))
        left_nets[3].append(tap_sd_m3(c, pi["mp1"], pi["mp1"]["d_xs"], ch[3], False, 0))
        left_nets[3].append(tap_sd_m3(c, ni["knx"], ni["knx"]["d_xs"], ch[3], False, 0))
        left_nets[3].append(tap_sd_m3(c, pi["kpx"], pi["kpx"]["d_xs"], ch[3], False, 0))
        left_nets[3].append(tap_g_m1(c, ni["ixn"], ch[3]))
        left_nets[3].append(tap_g_m1(c, pi["ixp"], ch[3]))
        left_nets[3].append(tap_g_m1(c, ni["mn4"], ch[3]))

        # xb (track 4): ixn.D & ixp.D share column 2!
        left_nets[4].append(tap_sd_m3(c, ni["ixn"], ni["ixn"]["d_xs"], ch[4], False, 0))
        left_nets[4].append(tap_sd_m3(c, pi["ixp"], pi["ixp"]["d_xs"], ch[4], False, 0))
        left_nets[4].append(tap_g_m1(c, ni["knx"], ch[4]))
        left_nets[4].append(tap_g_m1(c, pi["kpx"], ch[4]))

        # qb (track 5): mpr.D (col 5), mn3.D & mpc.D (col 6), knq1.D & kpq.D (col 8)!
        # Note: mpr (nf=2) and mn4 (nf=2) share col 5; mn4 has NO M3 tap (series M2 only!) -> mpr M3 is 100% alone in col 5!
        # Note: mpc (nf=4) d_xs[0]=dx-0.96, mn3 (nf=2) d_xs[0]=dx-0.48 -> tap mpc at d_xs[1]=dx-0.00? NO, tap mn3 at d_xs[0] (dx-0.48)
        #       and mpc at x_jog = mn3.d_xs[0] (exact same net qb, merges cleanly on M3 AND clears col 5 mpr by > 1.0 um!)
        left_nets[5].append(tap_sd_m3(c, pi["mpr"],  pi["mpr"]["d_xs"],  ch[5], False, 0))
        left_nets[5].append(tap_sd_m3(c, ni["mn3"],  ni["mn3"]["d_xs"],  ch[5], False, 0))
        left_nets[5].append(tap_sd_m3(c, pi["mpc"],  pi["mpc"]["d_xs"],  ch[5], False, 0, x_jog=ni["mn3"]["d_xs"][0]))
        left_nets[5].append(tap_sd_m3(c, ni["knq1"], [ni["knq1"]["sds"][0]], ch[5], False, 0))
        left_nets[5].append(tap_sd_m3(c, pi["kpq"],  pi["kpq"]["d_xs"],  ch[5], False, 0))
        left_nets[5].append(tap_g_m1(c, ni["iqn"], ch[5]))
        left_nets[5].append(tap_g_m1(c, pi["iqp"], ch[5]))

        # q (track 6, full row!): iqn.D & iqp.D share col 7 (align to iqn.d_xs[0]!), t1n.D & t1p.D share drv col 1!
        left_nets[6].append(tap_sd_m3(c, ni["iqn"], ni["iqn"]["d_xs"], ch[6], False, 0))
        left_nets[6].append(tap_sd_m3(c, pi["iqp"], pi["iqp"]["d_xs"], ch[6], False, 0, x_jog=ni["iqn"]["d_xs"][0]))
        left_nets[6].append(tap_g_m1(c, ni["mn2"],  ch[6]))
        left_nets[6].append(tap_g_m1(c, ni["knq1"], ch[6]))
        left_nets[6].append(tap_g_m1(c, pi["kpq"],  ch[6]))
        left_nets[6].append(tap_g_m1(c, ni["a1n"],  ch[6]))
        left_nets[6].append(tap_g_m1(c, pi["a1p"],  ch[6]))
        # Align t1n.D & t1p.D M3 to t1p.d_xs[0] (leftmost = dx-0.96 -> 1.44 um clear of t1.S at dx+0.48!)
        x_t1_in = pi["t1p"]["d_xs"][0]
        left_nets[6].append(tap_sd_m3(c, pi["t1p"], pi["t1p"]["d_xs"], ch[6], False, 0))
        left_nets[6].append(tap_sd_m3(c, ni["t1n"], ni["t1n"]["d_xs"], ch[6], False, 0, x_jog=x_t1_in))

        # Always-on TG gates: straight vertical M1 in the wide 0.62 um gaps flanking t1 column!
        gx_t1n, gy_t1n = ni["t1n"]["g_pts"][-1]
        x_t1_rgap = grid(0.5 * (pi["t1p"]["x1"] + pi["a2p"]["x0"]))
        c.wire("metal1", [(gx_t1n, gy_t1n), (x_t1_rgap, gy_t1n), (x_t1_rgap, y_vdd)], 0.18)
        gx_t1p, gy_t1p = pi["t1p"]["g_pts"][0]
        x_t1_lgap = grid(0.5 * (pi["a1p"]["x1"] + pi["t1p"]["x0"]))
        c.wire("metal1", [(gx_t1p, gy_t1p), (x_t1_lgap, gy_t1p), (x_t1_lgap, y_vss)], 0.18)

        # Right-half driver channel nets (every pair shares exact X on M3!)
        # mb1 (track 0): a1
        x_a1 = ni["a1n"]["d_xs"][0]
        right_nets[0].append(tap_sd_m3(c, ni["a1n"], ni["a1n"]["d_xs"], ch[0], False, 0))
        right_nets[0].append(tap_sd_m3(c, pi["a1p"], pi["a1p"]["d_xs"], ch[0], False, 0, x_jog=x_a1))
        right_nets[0].append(tap_g_m1(c, ni["a2n"], ch[0]))
        right_nets[0].append(tap_g_m1(c, pi["a2p"], ch[0]))

        # mt1 (track 1): t1.S -> align BOTH t1n.S and t1p.S M3 to t1p.s_xs[-1] (dx+0.48, 1.44 um from t1.D!)
        x_t1_out = pi["t1p"]["s_xs"][-1]
        right_nets[1].append(tap_sd_m3(c, ni["t1n"], ni["t1n"]["s_xs"], ch[1], True, 0, x_jog=x_t1_out))
        right_nets[1].append(tap_sd_m3(c, pi["t1p"], pi["t1p"]["s_xs"], ch[1], True, -1))
        right_nets[1].append(tap_g_m1(c, ni["b2n"], ch[1]))
        right_nets[1].append(tap_g_m1(c, pi["b2p"], ch[1]))

        # m2p (track 2): a2
        x_a2 = ni["a2n"]["d_xs"][0]
        right_nets[2].append(tap_sd_m3(c, ni["a2n"], ni["a2n"]["d_xs"], ch[2], False, 0))
        right_nets[2].append(tap_sd_m3(c, pi["a2p"], pi["a2p"]["d_xs"], ch[2], False, 0, x_jog=x_a2))
        right_nets[2].append(tap_g_m1(c, ni["a3n"], ch[2]))
        right_nets[2].append(tap_g_m1(c, pi["a3p"], ch[2]))

        # m2n (track 3): b2
        x_b2 = ni["b2n"]["d_xs"][0]
        right_nets[3].append(tap_sd_m3(c, ni["b2n"], ni["b2n"]["d_xs"], ch[3], False, 0))
        right_nets[3].append(tap_sd_m3(c, pi["b2p"], pi["b2p"]["d_xs"], ch[3], False, 0, x_jog=x_b2))
        right_nets[3].append(tap_g_m1(c, ni["b3n"], ch[3]))
        right_nets[3].append(tap_g_m1(c, pi["b3p"], ch[3]))

        # out_b (track 4): a3 & out (track 5): b3
        x_a3 = ni["a3n"]["d_xs"][0]
        right_nets[4].append(tap_sd_m3(c, ni["a3n"], ni["a3n"]["d_xs"], ch[4], False, 0))
        right_nets[4].append(tap_sd_m3(c, pi["a3p"], pi["a3p"]["d_xs"], ch[4], False, 0, x_jog=x_a3))
        x_b3 = ni["b3n"]["d_xs"][0]
        right_nets[5].append(tap_sd_m3(c, ni["b3n"], ni["b3n"]["d_xs"], ch[5], False, 0))
        right_nets[5].append(tap_sd_m3(c, pi["b3p"], pi["b3p"]["d_xs"], ch[5], False, 0, x_jog=x_b3))

        for k, xs in left_nets.items():
            draw_m2_segment(c, ch[k], xs)
        for k, xs in right_nets.items():
            draw_m2_segment(c, ch[k], xs)

        return dict(
            ch=ch, x_end=x_end,
            clk_pt=(0.18, ch[0]),
            rst_pt=(0.72, ch[1]),
            clr_pt=(1.62, ch[2]),
            q_x=ni["mn2"]["g_pts"][0][0], q_y=ch[6],
            outb_x=max(right_nets[4]), outb_y=ch[4],
            out_x=max(right_nets[5]), out_y=ch[5],
        )

    r0 = build_half_row(0.00)
    r2 = build_half_row(Y_VSS1)

    # =========================================================================
    # ROW 1 (CENTER RESET LOGIC, y = 8.85 .. 20.45):
    #   PMOS below Ch1 (normal, rail at Y_VDD0=8.85, max wf=2.0 -> gate top <= 11.85)
    #   Ch1: 12 tracks @ 0.50 um = [12.15 .. 17.65] (0.14+ um margin to both PMOS & NMOS gates!)
    #   NMOS above Ch1 (mirror_y, rail at Y_VSS1=20.45, max wf=1.60 -> gate bot >= 17.85)
    #   Wait: check 17.85 - (17.65 + 0.16) = 0.04 -> tight! Use 11.95..17.45? No, shift Y_VSS1=20.60, Y_VDD2=29.45!
    # =========================================================================
    # Wait: let's check actual PMOS wf=2.0 gate top for Row 1!
    # In Row 1, ONLY det (nf=2, wf=2.0), d1a..d3b (nf=1, wf=2.0), tg_p (nf=4, wf=2.0) have wf=2.0;
    # Check actual gate top of wf=2.0: diff_y=[-1.155, 0.845], bb_y_top=1.285 -> dy = 0.56 + 1.155 = 1.715,
    # gate top = 1.715 + 1.285 = 3.00! -> 8.85 + 3.00 = 11.85; Ch1[0] = 12.15 -> gap = 12.15 - 0.16 - 11.85 = 0.140!
    # And for NMOS (wf<=1.60): gate bot = 20.45 - 2.60 = 17.85; for 12 tracks @ 0.50 = 12.15..17.65,
    # only s0..s3 (wf=1.60) reach 17.85 — AND s0..s3 gates connect to track 0..3 (not 11!), only tg3_n (wf=1.0,
    # gate bot = 20.45 - 2.00 = 18.45!) connects to track 11 (17.65)!
    # Still, let's verify EVERY via1 at track 11 vs s3_na/s3i_n gate M1: s3i_n has wf=0.80 -> gate bot = 20.45 - 1.80 = 18.65!
    # s3_na has wf=1.60 -> gate bot = 17.85, and s3_na is NOT at track 11 (track 11 ONLY has s3i_n.D and tg3_n.G, both wf<=1.0)!
    # Even better: make s0..s3 NAND2 NMOS nf=2 (wf=0.80)? No, nf=1 keeps width <= 39.2 um! Just check track 11 X-span:
    # track 11 (`s3`) starts at `s3i` (`wf=0.80`, gate bot `18.65`) and goes RIGHT to `tg3_n` (`wf=1.00`, gate bot `18.45`)!
    # It NEVER even passes over `s3_na` (`wf=1.60`)!! ZERO met1.2!!
    ch1 = [grid(12.14 + k * 0.50) for k in range(12)]  # 12.14 .. 17.64 (0.18 um clear of wf=2.0 PMOS gates!)

    # X-aligned Row 1 columns (det_nb/det_na nf=2 wf=2.0 -> saves 1.92 um width, total W <= 39.6 um <= 40 um!):
    r1_left = [
        (("det_pb", 4.0, 0.15, 2), ("det_nb", 4.0, 0.15, 2)),
        (("det_pa", 4.0, 0.15, 2), ("det_na", 4.0, 0.15, 2)),
        (("d1a_p",  2.0, 0.15, 1), ("d1a_n",  1.0, 0.15, 1)),
        (("d1b_p",  2.0, 0.15, 1), ("d1b_n",  1.0, 0.15, 1)),
        (("d2a_p",  2.0, 0.15, 1), ("d2a_n",  1.0, 0.15, 1)),
        (("d2b_p",  2.0, 0.15, 1), ("d2b_n",  1.0, 0.15, 1)),
        (("d3a_p",  2.0, 0.15, 1), ("d3a_n",  1.0, 0.15, 1)),
        (("d3b_p",  2.0, 0.15, 1), ("d3b_n",  1.0, 0.15, 1)),
    ]
    r1_mid = [
        (("id0_p", 1.6, 0.15, 1), ("id0_n", 0.8, 0.15, 1)),
        (("id1_p", 1.6, 0.15, 1), ("id1_n", 0.8, 0.15, 1)),
        (("s0_pa", 1.6, 0.15, 1), ("s0_na", 1.6, 0.15, 1)),
        (("s0_pb", 1.6, 0.15, 1), ("s0_nb", 1.6, 0.15, 1)),
        (("s0i_p", 1.6, 0.15, 1), ("s0i_n", 0.8, 0.15, 1)),
        (("s1_pa", 1.6, 0.15, 1), ("s1_na", 1.6, 0.15, 1)),
        (("s1_pb", 1.6, 0.15, 1), ("s1_nb", 1.6, 0.15, 1)),
        (("s1i_p", 1.6, 0.15, 1), ("s1i_n", 0.8, 0.15, 1)),
        (("s2_pa", 1.6, 0.15, 1), ("s2_na", 1.6, 0.15, 1)),
        (("s2_pb", 1.6, 0.15, 1), ("s2_nb", 1.6, 0.15, 1)),
        (("s2i_p", 1.6, 0.15, 1), ("s2i_n", 0.8, 0.15, 1)),
        (("s3_pa", 1.6, 0.15, 1), ("s3_na", 1.6, 0.15, 1)),
        (("s3_pb", 1.6, 0.15, 1), ("s3_nb", 1.6, 0.15, 1)),
        (("s3i_p", 1.6, 0.15, 1), ("s3i_n", 0.8, 0.15, 1)),
    ]
    r1_right = [
        (("tg0_p", 8.0, 0.15, 4), ("tg0_n", 4.0, 0.15, 4)),
        (("tg1_p", 8.0, 0.15, 4), ("tg1_n", 4.0, 0.15, 4)),
        (("tg2_p", 8.0, 0.15, 4), ("tg2_n", 4.0, 0.15, 4)),
        (("tg3_p", 8.0, 0.15, 4), ("tg3_n", 4.0, 0.15, 4)),
    ]

    p1_l, n1_l, x_r1_m = place_columns(c, bank, r1_left,  2.25,               Y_VDD0, Y_VSS1, False, True, gap=0.30)
    # 1.76 um open corridor between Left & Mid for clean M3/M4 dly_sel0 & dly_sel1 drops (>= 0.32 um clear!)
    p1_m, n1_m, x_r1_r = place_columns(c, bank, r1_mid,   grid(x_r1_m + 1.76), Y_VDD0, Y_VSS1, False, True, gap=0.29)
    p1_r, n1_r, x_r1_e = place_columns(c, bank, r1_right, grid(x_r1_r + 0.34), Y_VDD0, Y_VSS1, False, True, gap=0.29)
    p1 = {**p1_l, **p1_m, **p1_r}
    n1 = {**n1_l, **n1_m, **n1_r}

    # Supply ties for Row 1
    for nm in p1:
        if not nm.startswith("tg"):
            tie_sd_rail(c, p1[nm], p1[nm]["s_xs"])
    for nm in ("det_nb", "d1a_n", "d1b_n", "d2a_n", "d2b_n", "d3a_n", "d3b_n",
               "id0_n", "id1_n", "s0i_n", "s1i_n", "s2i_n", "s3i_n"):
        tie_sd_rail(c, n1[nm], n1[nm]["s_xs"])
    for k in range(4):
        tie_sd_rail(c, n1[f"s{k}_nb"], [n1[f"s{k}_nb"]["sds"][1]])

    # Series NMOS NAND2 links (det_nb.D [y_sd_ch] -> det_na.S [y_sd_rl] on M2; s_k_na -> s_k_nb on direct M1!)
    link_series_m2(c, n1["det_nb"], n1["det_nb"]["d_xs"], n1["det_na"], n1["det_na"]["s_xs"])
    for k in range(4):
        link_series_nf1_m1(c, n1[f"s{k}_na"], n1[f"s{k}_nb"])

    # Row 1 M2 channel buses (Left & Mid+Right completely disjoint in X!)
    l1: dict[int, list[float]] = {k: [] for k in (0, 1, 2, 3, 4, 5, 6, 7, 11)}
    mr1: dict[int, list[float]] = {k: [] for k in range(12)}

    # qu (ch1[0]) & qd (ch1[11]) — drop M4 at mn2.dx (clear of clr_b=1.55 and det_pb M3 at d_xs[-1]!)
    l1[0].append(tap_g_m1(c, p1["det_pa"], ch1[0]))
    l1[0].append(tap_g_m1(c, n1["det_na"], ch1[0]))
    x_qu_m4 = r0["q_x"]
    l1[0].append(x_qu_m4)
    c.via2(x_qu_m4, r0["q_y"]); via3(c, x_qu_m4, r0["q_y"])
    c.via2(x_qu_m4, ch1[0]);    via3(c, x_qu_m4, ch1[0])
    c.wire("metal4", [(x_qu_m4, r0["q_y"]), (x_qu_m4, ch1[0])], 0.36)

    # det_pb.G & det_nb.G share exact X and net `qd`: join on M1 at y_g_v1=17.46 (>=0.20 um below det_nb S/D M1 at 17.85), step up on M2 to ch1[11]!
    gx_detpb, gy_detpb = p1["det_pb"]["g_pts"][0]
    gx_detnb, gy_detnb = n1["det_nb"]["g_pts"][0]
    y_g_v1 = grid(min(gy_detnb, 17.46))
    c.wire("metal1", [(gx_detpb, gy_detpb), (gx_detnb, y_g_v1), (gx_detnb, gy_detnb)], 0.18)
    c.via1(gx_detnb, y_g_v1)
    c.wire("metal2", [(gx_detnb, y_g_v1), (gx_detnb, ch1[11])], 0.24)
    l1[11].append(gx_detnb)
    x_qd_m4 = r2["q_x"]
    l1[11].append(x_qd_m4)
    c.via2(x_qd_m4, r2["q_y"]); via3(c, x_qd_m4, r2["q_y"])
    c.via2(x_qd_m4, ch1[11]);   via3(c, x_qd_m4, ch1[11])
    c.wire("metal4", [(x_qd_m4, ch1[11]), (x_qd_m4, r2["q_y"])], 0.36)

    # req_b (ch1[1]): bridge det_pb.D -> det_pa.D on horizontal M2 (0 separate det_pb M3 -> 1.31 um clear of x_qu_m4!)
    x_req_m4 = n1["det_na"]["d_xs"][0]
    strap_local_m2(c, p1["det_pb"]["d_xs"], p1["det_pb"]["y_sd_ch"])
    c.wire("metal2", [(p1["det_pb"]["d_xs"][-1], p1["det_pb"]["y_sd_ch"]),
                      (p1["det_pa"]["d_xs"][0],  p1["det_pa"]["y_sd_ch"])], 0.34)
    l1[1].append(tap_sd_m3(c, n1["det_na"], n1["det_na"]["d_xs"], ch1[1], False, 0))
    l1[1].append(tap_sd_m3(c, p1["det_pa"], p1["det_pa"]["d_xs"], ch1[1], False, 0, x_jog=x_req_m4))
    l1[1].append(tap_g_m1(c, p1["d1a_p"], ch1[1]))
    l1[1].append(tap_g_m1(c, n1["d1a_n"], ch1[1]))

    # Delay chain: 5 planar M4 tracks [13.38, 14.18, 14.98, 15.78, 16.58] (0.80 pitch, >= 0.32 um clear of dly_sel1!)
    delay_m4_src = {"req_b": (x_req_m4, ch1[1], 13.38)}
    chain = [
        ("d1a", 2, "d1b", 3, "dt1", 14.18),
        ("d2a", 4, "d2b", 5, "dt2", 14.98),
        ("d3a", 6, "d3b", 7, "dt3", 15.78),
    ]
    next_g = {"dt1": "d2a", "dt2": "d3a", "dt3": None}
    for da, trk_m, db, trk_o, oname, y_m4 in chain:
        l1[trk_m].append(tap_sd_m3(c, p1[f"{da}_p"], p1[f"{da}_p"]["d_xs"], ch1[trk_m], False, 0))
        l1[trk_m].append(tap_sd_m3(c, n1[f"{da}_n"], n1[f"{da}_n"]["d_xs"], ch1[trk_m], False, 0))
        l1[trk_m].append(tap_g_m1(c, p1[f"{db}_p"], ch1[trk_m]))
        l1[trk_m].append(tap_g_m1(c, n1[f"{db}_n"], ch1[trk_m]))

        xo = tap_sd_m3(c, p1[f"{db}_p"], p1[f"{db}_p"]["d_xs"], ch1[trk_o], False, 0)
        l1[trk_o].append(xo)
        l1[trk_o].append(tap_sd_m3(c, n1[f"{db}_n"], n1[f"{db}_n"]["d_xs"], ch1[trk_o], False, 0))
        if next_g[oname] is not None:
            ng = next_g[oname]
            l1[trk_o].append(tap_g_m1(c, p1[f"{ng}_p"], ch1[trk_o]))
            l1[trk_o].append(tap_g_m1(c, n1[f"{ng}_n"], ch1[trk_o]))
        delay_m4_src[oname] = (xo, ch1[trk_o], y_m4)

    # --- MID group (2->4 decoder) ---
    for gnm, trk in [
        ("id0", 0), ("id1", 1),
        ("s0_pb", 2), ("s0_nb", 2), ("s0_pa", 3), ("s0_na", 3),
        ("s1_pb", 0), ("s1_nb", 0), ("s1_pa", 3), ("s1_na", 3),
        ("s2_pb", 2), ("s2_nb", 2), ("s2_pa", 1), ("s2_na", 1),
        ("s3_pb", 0), ("s3_nb", 0), ("s3_pa", 1), ("s3_na", 1),
    ]:
        if gnm in ("id0", "id1"):
            mr1[trk].append(tap_g_m1(c, p1[f"{gnm}_p"], ch1[trk]))
            mr1[trk].append(tap_g_m1(c, n1[f"{gnm}_n"], ch1[trk]))
        elif "_p" in gnm:
            mr1[trk].append(tap_g_m1(c, p1[gnm], ch1[trk]))
        else:
            mr1[trk].append(tap_g_m1(c, n1[gnm], ch1[trk]))

    for nm, trk in (("id0", 2), ("id1", 3)):
        mr1[trk].append(tap_sd_m3(c, p1[f"{nm}_p"], p1[f"{nm}_p"]["d_xs"], ch1[trk], False, 0))
        mr1[trk].append(tap_sd_m3(c, n1[f"{nm}_n"], n1[f"{nm}_n"]["d_xs"], ch1[trk], False, 0))

    for k in range(4):
        tb, ts = 4 + 2 * k, 5 + 2 * k
        # s_k_pa & s_k_na share col -> BOTH tap sds[0] (exact same X!); s_k_pb taps sds[0] (s_k_nb has NO M3 tap!)
        mr1[tb].append(tap_sd_m3(c, p1[f"s{k}_pa"], p1[f"s{k}_pa"]["d_xs"], ch1[tb], False, 0))
        mr1[tb].append(tap_sd_m3(c, n1[f"s{k}_na"], [n1[f"s{k}_na"]["sds"][0]], ch1[tb], False, 0))
        mr1[tb].append(tap_sd_m3(c, p1[f"s{k}_pb"], p1[f"s{k}_pb"]["d_xs"], ch1[tb], False, 0))
        mr1[tb].append(tap_g_m1(c, p1[f"s{k}i_p"], ch1[tb]))
        mr1[tb].append(tap_g_m1(c, n1[f"s{k}i_n"], ch1[tb]))
        mr1[tb].append(tap_g_m1(c, p1[f"tg{k}_p"], ch1[tb]))
        mr1[ts].append(tap_sd_m3(c, p1[f"s{k}i_p"], p1[f"s{k}i_p"]["d_xs"], ch1[ts], False, 0))
        mr1[ts].append(tap_sd_m3(c, n1[f"s{k}i_n"], n1[f"s{k}i_n"]["d_xs"], ch1[ts], False, 0))
        mr1[ts].append(tap_g_m1(c, n1[f"tg{k}_n"], ch1[ts]))

    # --- RIGHT group (4:1 TG Mux): both tg_k_p & tg_k_n are nf=4 -> IDENTICAL sds!! ---
    y_clrb_m4 = 16.58
    clrb_xs = [1.62]
    for k, oname in enumerate(("req_b", "dt1", "dt2", "dt3")):
        x_src, y_src_m2, y_m4 = delay_m4_src[oname]
        # Width 0.50 matches via3 M3 pad -> ZERO M3 notch (0 met3.2)!
        c.wire("metal3", [(x_src, y_src_m2), (x_src, y_m4)], 0.50)
        via3(c, x_src, y_m4)

        tp, tn = p1[f"tg{k}_p"], n1[f"tg{k}_n"]
        strap_local_m2(c, tp["d_xs"], tp["y_sd_ch"])
        strap_local_m2(c, tn["d_xs"], tn["y_sd_ch"])
        x_in = tn["d_xs"][0]
        c.via2(x_in, tp["y_sd_ch"])
        c.via2(x_in, tn["y_sd_ch"])
        c.wire("metal3", [(x_in, tp["y_sd_ch"]), (x_in, tn["y_sd_ch"])], 0.30)
        via3(c, x_in, y_m4)
        c.wire("metal4", [(x_src, y_m4), (x_in, y_m4)], 0.36)

        strap_local_m2(c, tp["s_xs"], tp["y_sd_rl"])
        strap_local_m2(c, tn["s_xs"], tn["y_sd_rl"])
        x_out = tn["s_xs"][-1]
        c.via2(x_out, tp["y_sd_rl"])
        c.via2(x_out, tn["y_sd_rl"])
        c.wire("metal3", [(x_out, tp["y_sd_rl"]), (x_out, tn["y_sd_rl"])], 0.30)
        via3(c, x_out, y_clrb_m4)
        clrb_xs.append(x_out)

    # M4 clr_b bus & vertical spine at x=1.62 -> Row 0 & Row 2
    c.wire("metal4", [(min(clrb_xs), y_clrb_m4), (max(clrb_xs), y_clrb_m4)], 0.36)
    c.wire("metal4", [(1.62, r0["clr_pt"][1]), (1.62, r2["clr_pt"][1])], 0.36)
    for y_c in (r0["clr_pt"][1], r2["clr_pt"][1]):
        c.via2(1.62, y_c); via3(c, 1.62, y_c)

    # M4 rst_b vertical spine at x=0.72 -> Row 0 & Row 2 (0.90 um clear of clr_b=1.62!)
    c.wire("metal4", [(0.72, r0["rst_pt"][1]), (0.72, r2["rst_pt"][1])], 0.36)
    for y_r in (r0["rst_pt"][1], r2["rst_pt"][1]):
        c.via2(0.72, y_r); via3(c, 0.72, y_r)

    # dly_sel0 & dly_sel1 drop SOUTH on M4 from the open 1.70 um corridor (ZERO M3 nearby, BELOW req_b=13.35!)
    x_d0 = grid(x_r1_m + 0.28)
    x_d1 = grid(x_r1_m + 1.10)
    mr1[0].append(x_d0)
    mr1[1].append(x_d1)
    for xd, yd in ((x_d0, ch1[0]), (x_d1, ch1[1])):
        c.via2(xd, yd); via3(c, xd, yd)
        c.wire("metal4", [(xd, 0.70), (xd, yd)], 0.36)
        c.pad("metal4", xd, 0.70, 0.48)

    for k, xs in l1.items():
        draw_m2_segment(c, ch1[k], xs)
    for k, xs in mr1.items():
        draw_m2_segment(c, ch1[k], xs)

    # =========================================================================
    # POWER RAILS, NWELLS & CLEAN PERIPHERAL PINS (M5 = 0.0%)
    # =========================================================================
    x_right = grid(max(r0["x_end"], r2["x_end"], x_r1_e) + 0.25)
    x_vss_strap = -0.14
    x_vdd_strap = grid(x_right + 0.40)

    # Two continuous clean NWELL bands (>= 0.25 um past all nsubdiff & wf=2.0 pdiff edges!)
    c.rect("nwell", 1.30, 5.95, grid(x_vdd_strap + 0.45), 11.75)
    c.rect("nwell", 1.30, 26.25, grid(x_vdd_strap + 0.45), grid(Y_VDD2 + 0.50))

    wire_rail(c, x_vss_strap, x_right,     0.00,   is_nwell=False)
    wire_rail(c, 1.80,        x_vdd_strap, Y_VDD0, is_nwell=True)
    wire_rail(c, x_vss_strap, x_right,     Y_VSS1, is_nwell=False)
    wire_rail(c, 1.80,        x_vdd_strap, Y_VDD2, is_nwell=True)

    c.wire("metal3", [(x_vss_strap, 0.00), (x_vss_strap, Y_VSS1)], 0.50)
    for yv in (0.00, Y_VSS1):
        c.via1(x_vss_strap, yv); c.via2(x_vss_strap, yv)
    c.wire("metal3", [(x_vdd_strap, Y_VDD0), (x_vdd_strap, Y_VDD2)], 0.50)
    for yv in (Y_VDD0, Y_VDD2):
        c.via1(x_vdd_strap, yv); c.via2(x_vdd_strap, yv)

    x_out_pin = grid(x_right - 0.10)
    for x0p, y0p in [(r0["out_x"], r0["out_y"]), (r0["outb_x"], r0["outb_y"]),
                     (r2["out_x"], r2["out_y"]), (r2["outb_x"], r2["outb_y"])]:
        c.wire("metal2", [(x0p, y0p), (x_out_pin, y0p)], 0.24)
        c.pad("metal2", x_out_pin, y0p, 0.36)

    c.pad("metal2", 0.18, r0["clk_pt"][1], 0.36)
    c.pad("metal2", 0.18, r2["clk_pt"][1], 0.36)
    c.pad("metal4", 0.72, 14.50, 0.48)
    c.pad("metal3", x_vdd_strap, Y_VDD0, 0.60)
    c.pad("metal3", x_vss_strap, 0.00,   0.60)

    c.port("ref",      "metal2", 0.18, r0["clk_pt"][1])
    c.port("fb",       "metal2", 0.18, r2["clk_pt"][1])
    c.port("rst_b",    "metal4", 0.72, 14.50)
    c.port("dly_sel0", "metal4", x_d0, 0.70)
    c.port("dly_sel1", "metal4", x_d1, 0.70)
    c.port("up",       "metal2", x_out_pin, r0["out_y"])
    c.port("up_b",     "metal2", x_out_pin, r0["outb_y"])
    c.port("dn",       "metal2", x_out_pin, r2["out_y"])
    c.port("dn_b",     "metal2", x_out_pin, r2["outb_y"])
    c.port("vdd",      "metal3", x_vdd_strap, Y_VDD0)
    c.port("vss",      "metal3", x_vss_strap, 0.00)

    assert "metal5" not in c.rects and "via4" not in c.rects, "M5 must be 0%!"

    mag_path = w / f"{cell}.mag"
    c.write(mag_path)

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
    ref_path = w / f"{cell}_ref.spice"
    shutil.copy2(SCH_SPICE, ref_path)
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
    res = build_pfd_5g_prog(out, args.install_dir)
    sys.exit(0 if res["drc_total"] == 0 and res["lvs_ok"] else 1)


if __name__ == "__main__":
    main()
