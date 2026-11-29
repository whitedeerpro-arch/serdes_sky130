#!/usr/bin/env python3
"""Build SKY130A PDK 2-Bit Gear-Shift Active-Matching Charge Pump Layout (cp_5g_prog_pdk, M5 = 0%).

Implements ``cp_5g_prog_pdk`` from ``analog/pll/cp/spice/charge_pump_steer_v5_prog.spice``:
- Compact 3-row analog+digital architecture (M5 = 0.0%, <= 55 x 45 um):
    Row 0 (y =  0.00 .. 11.40): Single-stage cp_en NAND2/NOR2 logic (Left) + regular-MOS L=0.50 um S1/S2 mirror switches (Right)
    Row 1 (y = 11.40 .. 25.40): 8T rail-to-rail Servo OTA (West) + Slice-aligned NMOS mirrors (Center) + Xbd_n & Dummy Follower OTA (East)
    Row 2 (y = 25.40 .. 43.80): Xcsrv 8x10 um MIM1 (West) + Slice-aligned Rep/S0/S1/S2 switches & PMOS mirrors (Center) + Xcdum 11x11 um MIM1 (East)
- Exact ports: up up_b dn dn_b ibias icp_sel0 icp_sel1 cp_en vctrl vdd vss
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

SCH_SPICE = REPO / "analog/pll/cp/spice/charge_pump_steer_v5_prog.spice"
PLOT_MAG = REPO / "verification/layout/plot_mag.py"
MIM_MODEL = "sky130_fd_pr__cap_mim_m3_1"
EXPECTED_PORTS = ["up", "up_b", "dn", "dn_b", "ibias", "icp_sel0", "icp_sel1", "cp_en", "vctrl", "vdd", "vss"]


def grid(x: float) -> float:
    return round(round(x / 0.005) * 0.005, 3)


def via3(c: Cell, x: float, y: float) -> None:
    c.pad("metal3", x, y, 0.50)
    c.pad("via3",   x, y, 0.32)
    c.pad("metal4", x, y, 0.50)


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


class PrimBank:
    """Cache topc=1, botc=0 MOSFET primitives (reg & LVT) with redundant nwell stripped."""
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
            diff_y0 = min(r[1] for r in p.rects[df])
            diff_y1 = max(r[3] for r in p.rects[df])
            ct_y0 = min(r[1] for r in p.rects[ct])
            ct_y1 = max(r[3] for r in p.rects[ct])
            self.cache[key] = dict(
                cell=p, is_p=is_p, nf=nf, wf=wf, bb=bb,
                half_w=max(-bb[0], bb[2]), width=grid(bb[2] - bb[0]),
                diff_y0=diff_y0, diff_y1=diff_y1,
                ct_y0=ct_y0, ct_y1=ct_y1,
            )
        return self.cache[key]


def include_mos_aligned(
    c: Cell,
    meta: dict,
    dx: float,
    y_ref: float,
    mirror_y: bool,
    rail_gap: float = 0.56,
) -> dict:
    p = meta["cell"]
    is_p = meta["is_p"]
    if not mirror_y:
        dy = grid(y_ref + rail_gap - meta["diff_y0"])
        sd_y_lo = grid(dy + meta["ct_y0"])
        sd_y_hi = grid(dy + meta["ct_y1"])
        ch_dir = +1
    else:
        dy = grid(y_ref - rail_gap + meta["diff_y0"])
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
    if meta["nf"] >= 2 and meta["wf"] >= 0.95:
        off = 0.34 if meta["wf"] >= 2.5 else (0.30 if meta["wf"] >= 2.0 else 0.27)
        y_sd_ch = grid(sd_yc + ch_dir * off)
        y_sd_rl = grid(sd_yc - ch_dir * off)
    else:
        y_sd_ch = sd_yc
        y_sd_rl = sd_yc

    return dict(
        dx=dx, dy=dy, nf=meta["nf"], wf=meta["wf"], sds=sds, d_xs=sds[::2], s_xs=sds[1::2],
        g_pts=g_pts, x0=grid(dx + meta["bb"][0]), x1=grid(dx + meta["bb"][2]),
        sd_yc=sd_yc, y_sd_ch=y_sd_ch, y_sd_rl=y_sd_rl, y_rail=y_ref, ch_dir=ch_dir,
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
) -> tuple[dict[str, dict], dict[str, dict], float]:
    pi, ni = {}, {}
    cur = x_start
    for pspec, nspec in cols:
        pm = bank.mos(*pspec[1:]) if pspec else None
        nm = bank.mos(*nspec[1:]) if nspec else None
        half_w = max(pm["half_w"] if pm else 0.0, nm["half_w"] if nm else 0.0)
        dx = grid(cur + half_w)
        if pspec:
            pi[pspec[0]] = include_mos_aligned(c, pm, dx, y_rail_p, mirror_p)
        if nspec:
            ni[nspec[0]] = include_mos_aligned(c, nm, dx, y_rail_n, mirror_n)
        cur = grid(dx + half_w + gap)
    return pi, ni, cur


def place_strip_aligned(
    c: Cell,
    bank: PrimBank,
    specs: list[tuple[str, str, float, float, int]],
    x_start: float,
    y_ref: float,
    mirror_y: bool,
    gap: float = 0.40,
    rail_gap: float = 0.56,
) -> tuple[dict[str, dict], float]:
    infos = {}
    cur = x_start
    for nm, mshort, w_tot, l, nf in specs:
        meta = bank.mos(mshort, w_tot, l, nf)
        dx = grid(cur + meta["half_w"])
        infos[nm] = include_mos_aligned(c, meta, dx, y_ref, mirror_y, rail_gap)
        cur = grid(dx + meta["half_w"] + gap)
    return infos, cur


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
        c.wire("metal1", [(x, info["sd_yc"]), (x, info["y_rail"])], 0.22)


def strap_local_m2(c: Cell, xs: list[float], y_s: float) -> None:
    for x in xs:
        c.via1(x, y_s)
    if len(xs) > 1:
        c.wire("metal2", [(xs[0], y_s), (xs[-1], y_s)], 0.34)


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
        c.wire("metal2", [(min(xs), y), (max(xs), y)], 0.22)


def build_cp_5g_prog(out: Path, install_dir: Path | None = None) -> dict:
    cell = "cp_5g_prog_pdk"
    w = out / cell
    w.mkdir(parents=True, exist_ok=True)
    bank = PrimBank(w)
    c = Cell()

    # =========================================================================
    # GLOBAL 3-ROW FLOORPLAN (M5 = 0.0%, <= 55 x 45 um):
    #   Y_VSS0 =  0.00 -> Row 0 (cp_en logic + S1/S2 L=0.50 switches) -> Y_VDD0 = 11.40
    #   Y_VDD0 = 11.40 -> Row 1 (8T Servo OTA | Slice-aligned NMOS mirrors | Xbd_n & Dummy OTA) -> Y_VSS1 = 25.40
    #   Y_VSS1 = 25.40 -> Row 2 (Xcsrv MIM1 | Slice-aligned Rep/S0/S1/S2 switches & PMOS mirrors | Xcdum MIM1) -> Y_VDD1 = 43.90
    # =========================================================================
    Y_VSS0 = 0.00
    Y_VDD0 = 11.40
    Y_VSS1 = 25.40
    Y_VDD1 = 44.00

    # =========================================================================
    # ROW 0: Digital cp_en Logic (Left) + S1/S2 L=0.50 Mirror Switches (Right)
    # =========================================================================
    ch0 = [grid(3.32 + k * 0.52) for k in range(10)]  # 3.32 .. 8.00
    r0_left_cols = [
        (("icpen_p", "p", 4.0, 0.15, 2), ("icpen_n", "n", 2.0, 0.15, 1)),
        (("upb_pb",  "p", 4.0, 0.15, 2), ("upb_nb",  "n", 4.0, 0.15, 2)),
        (("upb_pa",  "p", 4.0, 0.15, 2), ("upb_na",  "n", 4.0, 0.15, 2)),
        (("up_pa",   "p", 8.0, 0.15, 4), ("up_na",   "n", 2.0, 0.15, 1)),
        (("up_pb",   "p", 8.0, 0.15, 4), ("up_nb",   "n", 2.0, 0.15, 1)),
        (("dn_pa",   "p", 8.0, 0.15, 4), ("dn_na",   "n", 2.0, 0.15, 1)),
        (("dn_pb",   "p", 8.0, 0.15, 4), ("dn_nb",   "n", 2.0, 0.15, 1)),
        (("dnb_pb",  "p", 4.0, 0.15, 2), ("dnb_nb",  "n", 4.0, 0.15, 2)),
        (("dnb_pa",  "p", 4.0, 0.15, 2), ("dnb_na",  "n", 4.0, 0.15, 2)),
    ]
    r0_right_cols = [
        (("isel0_p", "p", 2.0, 0.15, 1), ("isel0_n", "n", 1.0, 0.15, 1)),
        (("isel1_p", "p", 2.0, 0.15, 1), ("isel1_n", "n", 1.0, 0.15, 1)),
        (("s1_pgp",  "p", 4.0, 0.50, 2), ("s1_pgn",  "n", 2.0, 0.50, 2)),
        (("s1_pgo",  "p", 2.0, 0.50, 1), None),
        (("s1_ngp",  "p", 4.0, 0.50, 2), ("s1_ngn",  "n", 2.0, 0.50, 2)),
        (None,                           ("s1_ngo",  "n", 2.0, 0.50, 1)),
        (("s2_pgp",  "p", 4.0, 0.50, 2), ("s2_pgn",  "n", 2.0, 0.50, 2)),
        (("s2_pgo",  "p", 2.0, 0.50, 1), None),
        (("s2_ngp",  "p", 4.0, 0.50, 2), ("s2_ngn",  "n", 2.0, 0.50, 2)),
        (None,                           ("s2_ngo",  "n", 2.0, 0.50, 1)),
    ]
    p0_l, n0_l, x_r0_mid = place_columns(c, bank, r0_left_cols,  1.80,               Y_VDD0, Y_VSS0, True, False, gap=0.35)
    # 1.80 um open corridor between Left & Right for clean South M4 pins icp_sel0 & icp_sel1!
    x_r0_r0 = grid(x_r0_mid + 1.80)
    p0_r, n0_r, x_r0_end = place_columns(c, bank, r0_right_cols, x_r0_r0,            Y_VDD0, Y_VSS0, True, False, gap=0.35)
    p0, n0 = {**p0_l, **p0_r}, {**n0_l, **n0_r}

    for nm in ("icpen_n", "upb_nb", "up_na", "up_nb", "dn_na", "dn_nb", "dnb_nb", "isel0_n", "isel1_n", "s1_ngo", "s2_ngo"):
        tie_sd_rail(c, n0[nm], n0[nm]["s_xs"])
    for nm in ("icpen_p", "upb_pb", "upb_pa", "up_pa", "dn_pa", "dnb_pb", "dnb_pa", "isel0_p", "isel1_p", "s1_pgo", "s2_pgo"):
        tie_sd_rail(c, p0[nm], p0[nm]["s_xs"])

    link_series_m2(c, n0["upb_nb"], n0["upb_nb"]["d_xs"], n0["upb_na"], n0["upb_na"]["s_xs"])
    link_series_m2(c, n0["dnb_nb"], n0["dnb_nb"]["d_xs"], n0["dnb_na"], n0["dnb_na"]["s_xs"])
    link_series_m2(c, p0["up_pa"],  p0["up_pa"]["d_xs"],  p0["up_pb"],  p0["up_pb"]["s_xs"])
    link_series_m2(c, p0["dn_pa"],  p0["dn_pa"]["d_xs"],  p0["dn_pb"],  p0["dn_pb"]["s_xs"])
    for pb, pa in (("upb_pb", "upb_pa"), ("dnb_pb", "dnb_pa")):
        strap_local_m2(c, p0[pb]["d_xs"], p0[pb]["y_sd_ch"])
        c.wire("metal2", [(p0[pb]["d_xs"][-1], p0[pb]["y_sd_ch"]),
                          (p0[pa]["d_xs"][0],  p0[pa]["y_sd_ch"])], 0.34)
    for na, nb in (("up_na", "up_nb"), ("dn_na", "dn_nb")):
        strap_local_m2(c, n0[na]["d_xs"], n0[na]["y_sd_ch"])
        c.wire("metal2", [(n0[na]["d_xs"][-1], n0[na]["y_sd_ch"]),
                          (n0[nb]["d_xs"][0],  n0[nb]["y_sd_ch"])], 0.34)

    l0: dict[int, list[float]] = {k: [] for k in range(10)}
    for k in range(5):
        l0[k].append(0.30)
    for col_nm, trk in [
        ("icpen", 4), ("upb_pb", 4), ("upb_nb", 4), ("upb_pa", 0), ("upb_na", 0),
        ("up_pa", 1), ("up_na", 1), ("up_pb", 5), ("up_nb", 5),
        ("dn_pa", 3), ("dn_na", 3), ("dn_pb", 5), ("dn_nb", 5),
        ("dnb_pb", 4), ("dnb_nb", 4), ("dnb_pa", 2), ("dnb_na", 2),
    ]:
        if col_nm == "icpen":
            l0[trk].append(tap_g_m1(c, p0["icpen_p"], ch0[trk]))
            l0[trk].append(tap_g_m1(c, n0["icpen_n"], ch0[trk]))
        elif "_p" in col_nm:
            l0[trk].append(tap_g_m1(c, p0[col_nm], ch0[trk]))
        else:
            l0[trk].append(tap_g_m1(c, n0[col_nm], ch0[trk]))

    for pnm, nnm, trk in [
        ("icpen_p", "icpen_n", 5),
        ("upb_pa",  "upb_na",  6),
        ("up_pb",   "up_nb",   7),
        ("dn_pb",   "dn_nb",   8),
        ("dnb_pa",  "dnb_na",  9),
    ]:
        x_m3 = n0[nnm]["d_xs"][0]
        l0[trk].append(tap_sd_m3(c, n0[nnm], n0[nnm]["d_xs"], ch0[trk], False, 0))
        l0[trk].append(tap_sd_m3(c, p0[pnm], p0[pnm]["d_xs"], ch0[trk], False, 0, x_jog=x_m3))

    r0: dict[int, list[float]] = {k: [] for k in range(10)}
    for nm, is_p, trk, pk in [
        ("isel0_p", True, 0, 0), ("isel0_n", False, 0, 0),
        ("isel1_p", True, 2, 0), ("isel1_n", False, 2, 0),
        ("s1_pgn",  False, 0, 0), ("s1_pgp", True, 1, -1), ("s1_pgo", True, 0, 0),
        ("s1_ngn",  False, 0, 0), ("s1_ngp", True, 1, -1), ("s1_ngo", False, 1, 0),
        ("s2_pgn",  False, 2, 0), ("s2_pgp", True, 3, -1), ("s2_pgo", True, 2, 0),
        ("s2_ngn",  False, 2, 0), ("s2_ngp", True, 3, -1), ("s2_ngo", False, 3, 0),
    ]:
        info = p0[nm] if is_p else n0[nm]
        r0[trk].append(tap_g_m1(c, info, ch0[trk], pick=pk))

    for nm, trk in (("isel0", 1), ("isel1", 3)):
        r0[trk].append(tap_sd_m3(c, n0[f"{nm}_n"], n0[f"{nm}_n"]["d_xs"], ch0[trk], False, 0))
        r0[trk].append(tap_sd_m3(c, p0[f"{nm}_p"], p0[f"{nm}_p"]["d_xs"], ch0[trk], False, 0))

    for pnm, nnm, bias_trk, out_trk, off_nm, off_is_p in [
        ("s1_pgp", "s1_pgn", 4, 6, "s1_pgo", True),
        ("s1_ngp", "s1_ngn", 5, 7, "s1_ngo", False),
        ("s2_pgp", "s2_pgn", 4, 8, "s2_pgo", True),
        ("s2_ngp", "s2_ngn", 5, 9, "s2_ngo", False),
    ]:
        r0[bias_trk].append(tap_sd_m3(c, n0[nnm], n0[nnm]["d_xs"], ch0[bias_trk], False, 0))
        r0[bias_trk].append(tap_sd_m3(c, p0[pnm], p0[pnm]["d_xs"], ch0[bias_trk], False, 0))
        r0[out_trk].append(tap_sd_m3(c, n0[nnm], n0[nnm]["s_xs"], ch0[out_trk], True, 0))
        r0[out_trk].append(tap_sd_m3(c, p0[pnm], p0[pnm]["s_xs"], ch0[out_trk], True, 0))
        off_i = p0[off_nm] if off_is_p else n0[off_nm]
        r0[out_trk].append(tap_sd_m3(c, off_i, off_i["d_xs"], ch0[out_trk], False, 0))

    # =========================================================================
    # ROW 1 WEST (8T Servo OTA) & ROW 2 SLICE-ALIGNED CORE (Rep, S0, S1, S2)
    # =========================================================================
    ch1 = [grid(16.95 + k * 0.52) for k in range(8)]  # 16.95 .. 20.59
    r1_west_cols = [
        (("sla", "plvt", 4.0, 1.0, 2), ("sa",  "nlvt", 2.0, 1.0, 2)),
        (("slc", "plvt", 4.0, 1.0, 2), ("st",  "n",    1.0, 1.0, 1)),
        (("slb", "plvt", 4.0, 1.0, 2), ("sb",  "nlvt", 2.0, 1.0, 2)),
        (("sld", "plvt", 4.0, 1.0, 2), ("sn1", "n",    4.0, 1.0, 2)),
        (None,                         ("sn2", "n",    4.0, 1.0, 2)),
    ]
    p1_w, n1_w, x_r1_w = place_columns(c, bank, r1_west_cols, 0.55, Y_VDD0, Y_VSS1, False, True, gap=0.29)

    # --- SLICE-ALIGNED CORE PLACEMENT (Rep, S0, S1, S2) ---
    # Every slice occupies its OWN exclusive X column across Row 1 NMOS mirror, Row 2 NMOS switches,
    # Row 2 PMOS switches, and Row 2 PMOS mirror -> ZERO inter-slice M2/M3 crossings!!
    slices_spec = [
        ("r", ("nr", "n", 2.5, 0.50, 1), [("nsr", "n", 2.0, 0.15, 1)],
              [("psr", "p", 6.0, 0.15, 2)], ("pr", "p", 14.0, 0.50, 2)),
        ("0", ("n0", "n", 5.0, 0.50, 2), [("ns0", "n", 4.0, 0.15, 2), ("nd0", "n", 4.0, 0.15, 2)],
              [("ps0", "p", 12.0, 0.15, 4), ("pd0", "p", 12.0, 0.15, 4)], ("p0", "p", 28.0, 0.50, 4)),
        ("1", ("n1", "n", 5.0, 0.50, 2), [("ns1", "n", 4.0, 0.15, 2), ("nd1", "n", 4.0, 0.15, 2)],
              [("ps1", "p", 12.0, 0.15, 4), ("pd1", "p", 12.0, 0.15, 4)], ("p1", "p", 28.0, 0.50, 4)),
        ("2", ("n2", "n", 10.0, 0.50, 4), [("ns2", "n", 8.0, 0.15, 4), ("nd2", "n", 8.0, 0.15, 4)],
              [("ps2", "p", 24.0, 0.15, 8), ("pd2", "p", 24.0, 0.15, 8)], ("p2", "p", 56.0, 0.50, 8)),
    ]
    n1_mir, sw_n, sw_p, mir_p = {}, {}, {}, {}
    slice_bounds = {}
    x_sl = grid(max(x_r1_w + 0.50, 15.10))  # Strictly clear of n1_w["sn2"] (>= 0.50 um diff gap!)
    Y_SWP_TOP = 35.55
    for sid, nm_sp, swn_list, swp_list, pm_sp in slices_spec:
        nm_m = bank.mos(*nm_sp[1:])
        pm_m = bank.mos(*pm_sp[1:])
        swn_ms = [(s[0], bank.mos(*s[1:])) for s in swn_list]
        swp_ms = [(s[0], bank.mos(*s[1:])) for s in swp_list]
        w_swn = sum(m["width"] for _, m in swn_ms) + 0.32 * (len(swn_ms) - 1)
        w_swp = sum(m["width"] for _, m in swp_ms) + 0.30 * (len(swp_ms) - 1)
        w_sl = grid(max(nm_m["width"], pm_m["width"], w_swn, w_swp))
        xc_sl = grid(x_sl + 0.5 * w_sl)
        n1_mir[nm_sp[0]] = include_mos_aligned(c, nm_m, xc_sl, Y_VSS1, True)
        mir_p[pm_sp[0]]  = include_mos_aligned(c, pm_m, xc_sl, Y_VDD1, True)
        cur_n = grid(xc_sl - 0.5 * w_swn)
        for snm, sm in swn_ms:
            sw_n[snm] = include_mos_aligned(c, sm, grid(cur_n + sm["half_w"]), Y_VSS1, False)
            cur_n = grid(cur_n + sm["width"] + 0.32)
        cur_p = grid(xc_sl - 0.5 * w_swp)
        for snm, sm in swp_ms:
            sw_p[snm] = include_mos_aligned(c, sm, grid(cur_p + sm["half_w"]), Y_SWP_TOP, True, rail_gap=0.45)
            cur_p = grid(cur_p + sm["width"] + 0.30)
        slice_bounds[sid] = (x_sl, grid(x_sl + w_sl), xc_sl)
        x_sl = grid(x_sl + w_sl + 0.42)
    x_core_end = x_sl

    # Row 1 East Top NMOS: Xbd_n, Xa, Xb, Xt (Xt on far right & Xa taps right contacts -> [37.0..40.5] 100% M3-free!)
    r1_n_e_specs = [
        ("bd_n", "n",    2.5,  0.50, 1),
        ("a",    "nlvt", 12.0, 1.0,  4),
        ("b",    "nlvt", 12.0, 1.0,  4),
        ("t",    "n",    2.5,  0.50, 1),
    ]
    n1_e, x_r1_ne = place_strip_aligned(c, bank, r1_n_e_specs, grid(n1_mir["n2"]["x1"] + 0.55), Y_VSS1, True, gap=0.33)

    # Row 1 East Bottom PMOS: Xla, Xlb (48/1 LVT nf=12 wf=4.0)
    r1_p_e_specs = [
        ("la", "plvt", 48.0, 1.0, 12),
        ("lb", "plvt", 48.0, 1.0, 12),
    ]
    p1_e, x_r1_pe = place_strip_aligned(c, bank, r1_p_e_specs, grid(x_r1_w + 0.60), Y_VDD0, False, gap=0.40)

    p1 = {**p1_w, **p1_e}
    n1 = {**n1_w, **n1_mir, **n1_e}

    for nm in p1:
        tie_sd_rail(c, p1[nm], p1[nm]["s_xs"])
    for nm in ("st", "sn1", "sn2", "nr", "n0", "n1", "n2", "bd_n", "t"):
        tie_sd_rail(c, n1[nm], n1[nm]["s_xs"])
    for nm in mir_p:
        tie_sd_rail(c, mir_p[nm], mir_p[nm]["s_xs"])

    # --- Row 1 Ch1 Buses ---
    w1: dict[int, list[float]] = {k: [] for k in range(5)}
    e1: dict[int, list[float]] = {k: [] for k in range(5)}
    f1: dict[int, list[float]] = {5: [], 6: [], 7: []}

    # 8T Servo OTA (West)
    for nm, is_p, trk, target in [
        ("sla", True, 0, w1), ("slc", True, 0, w1), ("slb", True, 1, w1), ("sld", True, 1, w1),
        ("sn1", False, 2, w1), ("sn2", False, 2, w1),
        ("sa",  False, 4, w1), ("sb",  False, 6, f1), ("st", False, 7, f1),
    ]:
        info = p1[nm] if is_p else n1[nm]
        target[trk].append(tap_g_m1(c, info, ch1[trk]))

    w1[0].append(tap_sd_m3(c, p1["sla"], p1["sla"]["d_xs"], ch1[0], False, 0))
    w1[0].append(tap_sd_m3(c, n1["sa"],  n1["sa"]["d_xs"],  ch1[0], False, 0, x_jog=p1["sla"]["d_xs"][0]))
    w1[1].append(tap_sd_m3(c, p1["slb"], p1["slb"]["d_xs"], ch1[1], False, 0))
    w1[1].append(tap_sd_m3(c, n1["sb"],  n1["sb"]["d_xs"],  ch1[1], False, 0, x_jog=p1["slb"]["d_xs"][0]))
    w1[2].append(tap_sd_m3(c, p1["sld"], p1["sld"]["d_xs"], ch1[2], False, -1))
    w1[2].append(tap_sd_m3(c, n1["sn1"], n1["sn1"]["d_xs"], ch1[2], False, -1))
    w1[3].append(tap_sd_m3(c, n1["sa"],  n1["sa"]["s_xs"],  ch1[3], True, 0))
    w1[3].append(tap_sd_m3(c, n1["st"],  n1["st"]["d_xs"],  ch1[3], False, 0, x_jog=n1["st"]["dx"] + 0.35))
    w1[3].append(tap_sd_m3(c, n1["sb"],  n1["sb"]["s_xs"],  ch1[3], True, 0))
    f1[5].append(tap_sd_m3(c, p1["slc"], p1["slc"]["d_xs"], ch1[5], False, 0))
    f1[5].append(tap_sd_m3(c, n1["sn2"], n1["sn2"]["d_xs"], ch1[5], False, -1))

    # NMOS mirrors & Dummy Follower OTA (Center + East)
    # Note: bd_n is diode-connected (G==D==ibias): connect bd_n.G directly to bd_n.D on M1 (avoids close via1/via2 met2.2!)
    for nm, is_p, trk, target in [
        ("nr",   False, 7, f1), ("n0", False, 7, f1), ("t", False, 7, f1),
        ("n1",   False, 3, e1), ("n2", False, 4, e1),
        ("a",    False, 6, f1), ("b",  False, 0, e1),
        ("la",   True,  1, e1), ("lb", True,  1, e1),
    ]:
        info = p1[nm] if is_p else n1[nm]
        target[trk].append(tap_g_m1(c, info, ch1[trk]))

    gx_bd, gy_bd = n1["bd_n"]["g_pts"][0]
    xd_bd = n1["bd_n"]["d_xs"][0]
    # Fill same-net M1 corner between bd_n.G (gx_bd, gy_bd) and bd_n.D (xd_bd) -> 0 met1.2 notch!
    c.rect("metal1", grid(xd_bd - 0.13), grid(gy_bd - 0.16), grid(gx_bd + 0.14), grid(n1["bd_n"]["sd_yc"] - 0.40))
    c.wire("metal1", [(xd_bd, gy_bd), (xd_bd, n1["bd_n"]["sd_yc"])], 0.26)
    f1[7].append(tap_sd_m3(c, n1["bd_n"], n1["bd_n"]["d_xs"], ch1[7], False, 0))
    e1[2].append(tap_sd_m3(c, n1["t"],    n1["t"]["d_xs"],    ch1[2], False, 0))
    e1[1].append(tap_sd_m3(c, p1["la"],   p1["la"]["d_xs"],   ch1[1], False, 0))
    # Tap Xa.D on d_xs[-1], Xb.D on d_xs[1] (center=0.00 -> 2.8 um clear of Xa.D & 1.08 um clear of Xb.S!)
    e1[1].append(tap_sd_m3(c, n1["a"],    n1["a"]["d_xs"],    ch1[1], False, -1))
    e1[2].append(tap_sd_m3(c, n1["a"],    n1["a"]["s_xs"],    ch1[2], True, -1))
    e1[0].append(tap_sd_m3(c, n1["b"],    n1["b"]["d_xs"],    ch1[0], False, 1))
    e1[2].append(tap_sd_m3(c, n1["b"],    n1["b"]["s_xs"],    ch1[2], True, -1))
    e1[0].append(tap_sd_m3(c, p1["lb"],   p1["lb"]["d_xs"],   ch1[0], False, 0))

    # =========================================================================
    # ROW 2: Xcsrv MIM1 (West) | Slice-Aligned Core (Center) | Xcdum MIM1 (East)
    # =========================================================================
    mim_csrv, csrv_m3, csrv_m4 = draw_mim(w, "csrv_8x10",   8.0, 10.0)
    mim_cdum, cdum_m3, cdum_m4 = draw_mim(w, "cdum_9p5x12", 9.5, 12.75)
    cx_csrv, cy_csrv = 3.80, 34.60   # mimcap x=[-0.2..7.8], M3 right=9.46 (0.67 um >> 0.40 clear of x_rep_m4=10.35!)
    x_vctrl_m4 = grid(x_core_end + 0.30)
    x_dum_m4   = grid(x_core_end + 1.20)
    cx_cdum, cy_cdum = grid(max(x_dum_m4 + 1.90 + 4.75, 45.60)), 34.80
    c.include(mim_csrv, dx=cx_csrv, dy=cy_csrv)
    c.include(mim_cdum, dx=cx_cdum, dy=cy_cdum)
    csrv_m3p = (grid(cx_csrv + csrv_m3[0]), grid(cy_csrv + csrv_m3[1]))
    csrv_m4p = (grid(cx_csrv + csrv_m4[0]), grid(cy_csrv + csrv_m4[1]))
    cdum_m3p = (grid(cx_cdum + cdum_m3[0]), grid(cy_cdum + cdum_m3[1]))
    cdum_m4p = (grid(cx_cdum + cdum_m4[0]), grid(cy_cdum + cdum_m4[1]))

    # Slice-internal mirror <-> switch source straps: M3 jumper placed at SLICE CENTER xc_sl
    for sid, nm_sp, swn_list, swp_list, pm_sp in slices_spec:
        mnm, pnm = nm_sp[0], pm_sp[0]
        _, _, xc_sl = slice_bounds[sid]

        # NMOS mirror drain -> NMOS switch sources
        # For nsr (nf=1, wf=2.0): separate source (sd_yc-0.32) & drain (sd_yc+0.32) vertically by 0.64 um -> 0 met2.2!
        y_sw_ns = grid(sw_n["nsr"]["sd_yc"] - 0.32) if sid == "r" else sw_n[swn_list[0][0]]["y_sd_rl"]
        n_s_xs = []
        for s in swn_list:
            snm = s[0]
            xs_s = [sw_n[snm]["sds"][1]] if sw_n[snm]["nf"] == 1 else sw_n[snm]["s_xs"]
            strap_local_m2(c, xs_s, y_sw_ns)
            n_s_xs.extend(xs_s)
        if len(n_s_xs) > 1:
            c.wire("metal2", [(min(n_s_xs), y_sw_ns), (max(n_s_xs), y_sw_ns)], 0.34)
        y_nm_d = n1[mnm]["y_sd_ch"]
        strap_local_m2(c, n1[mnm]["d_xs"], y_nm_d)
        xn_m3 = grid(sw_n["nsr"]["sds"][1] + 0.35) if sid == "r" else xc_sl
        c.wire("metal2", [(min(xn_m3, min(n1[mnm]["d_xs"])), y_nm_d), (max(xn_m3, max(n1[mnm]["d_xs"])), y_nm_d)], 0.34)
        c.wire("metal2", [(min(xn_m3, min(n_s_xs)), y_sw_ns), (max(xn_m3, max(n_s_xs)), y_sw_ns)], 0.34)
        c.via2(xn_m3, y_nm_d)
        c.via2(xn_m3, y_sw_ns)
        c.wire("metal3", [(xn_m3, y_nm_d), (xn_m3, y_sw_ns)], 0.34)

        # PMOS mirror drain -> PMOS switch sources
        y_sw_ps = sw_p[swp_list[0][0]]["y_sd_rl"]
        p_s_xs = []
        for s in swp_list:
            snm = s[0]
            strap_local_m2(c, sw_p[snm]["s_xs"], y_sw_ps)
            p_s_xs.extend(sw_p[snm]["s_xs"])
        if len(p_s_xs) > 1:
            c.wire("metal2", [(min(p_s_xs), y_sw_ps), (max(p_s_xs), y_sw_ps)], 0.34)
        y_pm_d = mir_p[pnm]["y_sd_ch"]
        strap_local_m2(c, mir_p[pnm]["d_xs"], y_pm_d)
        xp_m3 = grid(sw_p["psr"]["s_xs"][0] + 0.40) if sid == "r" else xc_sl
        c.wire("metal2", [(min(xp_m3, min(mir_p[pnm]["d_xs"])), y_pm_d), (max(xp_m3, max(mir_p[pnm]["d_xs"])), y_pm_d)], 0.34)
        c.wire("metal2", [(min(xp_m3, min(p_s_xs)), y_sw_ps), (max(xp_m3, max(p_s_xs)), y_sw_ps)], 0.34)
        c.via2(xp_m3, y_pm_d)
        c.via2(xp_m3, y_sw_ps)
        c.wire("metal3", [(xp_m3, y_sw_ps), (xp_m3, y_pm_d)], 0.34)

    # Row 2 Switch Channel Ch2 (28.74 .. 31.24)
    ch2 = [grid(28.74 + k * 0.50) for k in range(6)]
    b2: dict[int, list[float]] = {k: [] for k in range(6)}
    for k in range(3):
        b2[0].append(tap_g_m1(c, sw_n[f"ns{k}"], ch2[0]))
        b2[1].append(tap_g_m1(c, sw_n[f"nd{k}"], ch2[1]))
        b2[4].append(tap_g_m1(c, sw_p[f"ps{k}"], ch2[4]))
        b2[5].append(tap_g_m1(c, sw_p[f"pd{k}"], ch2[5]))
        b2[2].append(tap_sd_m3(c, sw_n[f"ns{k}"], sw_n[f"ns{k}"]["d_xs"], ch2[2], False, 0))
        b2[3].append(tap_sd_m3(c, sw_n[f"nd{k}"], sw_n[f"nd{k}"]["d_xs"], ch2[3], False, -1))
        b2[2].append(tap_sd_m3(c, sw_p[f"ps{k}"], sw_p[f"ps{k}"]["d_xs"], ch2[2], False, 0))
        b2[3].append(tap_sd_m3(c, sw_p[f"pd{k}"], sw_p[f"pd{k}"]["d_xs"], ch2[3], False, -1))

    # Replica switch gates (ZERO crossing!):
    #   Xpsr.G (VSS): straight DOWN on M1 at x = 14.80 (left of nsr!) to Y_VSS1
    #   Xnsr.G (VDD): step up on M1 to y_nsr_g=28.26 (>=0.16 um clear of S/D M1 27.935 & ch2[0]=28.74!) -> M2 west to 14.10 -> M1 UP to Y_VDD1
    gx_psr, gy_psr = sw_p["psr"]["g_pts"][0]
    c.wire("metal1", [(gx_psr, gy_psr), (14.80, gy_psr), (14.80, Y_VSS1)], 0.20)
    gx_nsr, gy_nsr = sw_n["nsr"]["g_pts"][0]
    y_nsr_g = 28.26
    c.wire("metal1", [(gx_nsr, gy_nsr), (gx_nsr, y_nsr_g)], 0.18)
    c.via1(gx_nsr, y_nsr_g)
    c.wire("metal2", [(14.10, y_nsr_g), (gx_nsr, y_nsr_g)], 0.24)
    c.via1(14.10, y_nsr_g)
    c.wire("metal1", [(14.10, y_nsr_g), (14.10, Y_VDD1)], 0.20)

    # Replica drain node `rep`: Xnsr.D (sd_yc+0.32 -> 0.64 um above nsr.S!) <-> Xpsr.D <-> Xcsrv M3 <-> Row 1 Ch1[4]
    y_nsr_d = grid(sw_n["nsr"]["sd_yc"] + 0.32)
    x_rep_m3 = sw_p["psr"]["d_xs"][0]
    strap_local_m2(c, [sw_n["nsr"]["sds"][0]], y_nsr_d)
    strap_local_m2(c, sw_p["psr"]["d_xs"],     sw_p["psr"]["y_sd_ch"])
    c.wire("metal2", [(min(x_rep_m3, sw_n["nsr"]["sds"][0]), y_nsr_d),
                      (max(x_rep_m3, sw_n["nsr"]["sds"][0]), y_nsr_d)], 0.34)
    c.via2(x_rep_m3, y_nsr_d)
    c.via2(x_rep_m3, sw_p["psr"]["y_sd_ch"])
    c.wire("metal3", [(x_rep_m3, y_nsr_d), (x_rep_m3, sw_p["psr"]["y_sd_ch"])], 0.34)
    # Xcsrv M3 right=9.46 -> x_rep_m4=10.35 (0.67 >= 0.40 met3.3d, 2.33 >= 1.34 capm.11, 1.25 um left of sn1/sld!)
    x_rep_m4 = 10.35
    c.wire("metal3", [csrv_m3p, (x_rep_m4, csrv_m3p[1]), (x_rep_m4, sw_p["psr"]["y_sd_ch"])], 0.44)
    c.via2(x_rep_m4, sw_p["psr"]["y_sd_ch"])
    c.wire("metal2", [(x_rep_m4, sw_p["psr"]["y_sd_ch"]), (x_rep_m3, sw_p["psr"]["y_sd_ch"])], 0.34)
    via3(c, x_rep_m4, sw_p["psr"]["y_sd_ch"])
    w1[4].append(x_rep_m4)
    c.via2(x_rep_m4, ch1[4]); via3(c, x_rep_m4, ch1[4])
    c.wire("metal4", [(x_rep_m4, ch1[4]), (x_rep_m4, sw_p["psr"]["y_sd_ch"])], 0.36)

    # =========================================================================
    # INTER-ROW PLANAR VERTICAL M4 SPINES (all >= 0.90 um apart, strictly clear of MIM1 & M3!)
    # =========================================================================
    for x_m4, t0, t2 in [
        (11.25, 6, 4),  # up_en_b
        (12.15, 7, 5),  # up_en
        (13.05, 8, 0),  # dn_en
        (13.95, 9, 1),  # dn_en_b
    ]:
        l0[t0].append(x_m4)
        b2[t2].append(x_m4)
        c.via2(x_m4, ch0[t0]); via3(c, x_m4, ch0[t0])
        c.via2(x_m4, ch2[t2]); via3(c, x_m4, ch2[t2])
        c.wire("metal4", [(x_m4, ch0[t0]), (x_m4, ch2[t2])], 0.36)

    # 2) vctrl & dum in open corridor EAST of Center Core (strictly >= 1.90 um left of Xcdum!)
    f1[6].append(x_vctrl_m4); b2[2].append(x_vctrl_m4)
    c.via2(x_vctrl_m4, ch1[6]); via3(c, x_vctrl_m4, ch1[6])
    c.via2(x_vctrl_m4, ch2[2]); via3(c, x_vctrl_m4, ch2[2])
    c.wire("metal4", [(x_vctrl_m4, ch1[6]), (x_vctrl_m4, grid(Y_VDD1 - 0.10))], 0.44)
    c.pad("metal4", x_vctrl_m4, grid(Y_VDD1 - 0.10), 0.52)

    e1[0].append(x_dum_m4); b2[3].append(x_dum_m4)
    c.via2(x_dum_m4, ch1[0]); via3(c, x_dum_m4, ch1[0])
    c.via2(x_dum_m4, ch2[3]); via3(c, x_dum_m4, ch2[3])
    c.wire("metal4", [(x_dum_m4, ch1[0]), (x_dum_m4, cdum_m4p[1]), cdum_m4p], 0.44)

    # 3) vbp_srv: align Xcsrv top-plate drop to slc.d_xs[0] (reuses existing via2 -> 0 via2.2!)
    x_vbp_r0 = p0["s1_pgp"]["d_xs"][0]
    r0[4].append(x_vbp_r0); f1[5].append(x_vbp_r0)
    via3(c, x_vbp_r0, ch0[4])
    c.via2(x_vbp_r0, ch1[5]); via3(c, x_vbp_r0, ch1[5])
    c.wire("metal4", [(x_vbp_r0, ch0[4]), (x_vbp_r0, ch1[5])], 0.36)

    x_csrv_drop = p1["slc"]["d_xs"][0]
    via3(c, x_csrv_drop, ch1[5])
    c.wire("metal4", [(x_csrv_drop, ch1[5]), (x_csrv_drop, csrv_m4p[1]), csrv_m4p], 0.44)

    y_mp_g = mir_p["pr"]["g_pts"][0][1]
    c.wire("metal1", [mir_p["pr"]["g_pts"][0], mir_p["p0"]["g_pts"][-1]], 0.24)
    x_vbp_mp = mir_p["pr"]["g_pts"][0][0]
    f1[5].append(x_vbp_mp)
    c.via1(x_vbp_mp, y_mp_g); c.via2(x_vbp_mp, y_mp_g); via3(c, x_vbp_mp, y_mp_g)
    c.via2(x_vbp_mp, ch1[5]); via3(c, x_vbp_mp, ch1[5])
    c.wire("metal4", [(x_vbp_mp, ch1[5]), (x_vbp_mp, y_mp_g)], 0.36)

    # 4) ibias: Row 0 Right r0[5] <-> Row 1 f1[7] at x_ib_m4 = n0["s1_ngn"]["d_xs"][0] (exact same X as s1_ngn.D!) -> South pin!
    x_ib_m4 = n0["s1_ngn"]["d_xs"][0]
    r0[5].append(x_ib_m4); f1[7].append(x_ib_m4)
    via3(c, x_ib_m4, ch0[5])
    c.via2(x_ib_m4, ch1[7]); via3(c, x_ib_m4, ch1[7])
    c.wire("metal4", [(x_ib_m4, 0.70), (x_ib_m4, ch1[7])], 0.36)
    c.pad("metal4", x_ib_m4, 0.70, 0.50)

    # 5) gn1 & gn2: align to s1_ngn.s_xs[0] & s2_ngn.s_xs[0] (exact same X as Row 0 M3 -> 0 via2.2!) -> Row 1 e1[3], e1[4]
    for x_m4, t0, t1 in (
        (n0["s1_ngn"]["s_xs"][0], 7, 3),
        (n0["s2_ngn"]["s_xs"][0], 9, 4),
    ):
        r0[t0].append(x_m4); e1[t1].append(x_m4)
        via3(c, x_m4, ch0[t0])
        c.via2(x_m4, ch1[t1]); via3(c, x_m4, ch1[t1])
        c.wire("metal4", [(x_m4, ch0[t0]), (x_m4, ch1[t1])], 0.36)

    # 6) gp1 & gp2: align to s1_pgn.s_xs[0] & s2_pgn.s_xs[0] -> straight UP on M4 to y_mp_g -> M1 horizontal to p1.G / p2.G!
    for x_lane, t0, mp_nm in (
        (n0["s1_pgn"]["s_xs"][0], 6, "p1"),
        (n0["s2_pgn"]["s_xs"][0], 8, "p2"),
    ):
        r0[t0].append(x_lane)
        gx_mp, gy_mp = mir_p[mp_nm]["g_pts"][0]
        # Connect M4 straight up at x_lane to gy_mp (strictly inside y=35.80 gate gap, 1.40 um above sw_p M2!)
        via3(c, x_lane, ch0[t0])
        c.via1(x_lane, gy_mp); c.via2(x_lane, gy_mp); via3(c, x_lane, gy_mp)
        c.wire("metal4", [(x_lane, ch0[t0]), (x_lane, gy_mp)], 0.36)
        c.wire("metal1", [(min(gx_mp, x_lane), gy_mp), (max(gx_mp, x_lane), gy_mp)], 0.24)

    # 7) icp_sel0 & icp_sel1 South pins in open corridor [x_r0_mid .. x_r0_r0] (ZERO M3 nearby!)
    x_s0 = grid(x_r0_mid + 0.30)
    x_s1 = grid(x_r0_mid + 1.15)
    r0[0].append(x_s0); r0[2].append(x_s1)
    for xs_p, yt in ((x_s0, ch0[0]), (x_s1, ch0[2])):
        c.via2(xs_p, yt); via3(c, xs_p, yt)
        c.wire("metal4", [(xs_p, 0.70), (xs_p, yt)], 0.36)
        c.pad("metal4", xs_p, 0.70, 0.50)

    for k, xs in l0.items(): draw_m2_segment(c, ch0[k], xs)
    for k, xs in r0.items(): draw_m2_segment(c, ch0[k], xs)
    for k, xs in w1.items(): draw_m2_segment(c, ch1[k], xs)
    for k, xs in e1.items(): draw_m2_segment(c, ch1[k], xs)
    for k, xs in f1.items(): draw_m2_segment(c, ch1[k], xs)
    for k, xs in b2.items(): draw_m2_segment(c, ch2[k], xs)

    # =========================================================================
    # POWER RAILS, NWELLS & CLEAN PERIPHERAL PINS (M5 = 0.0%, W <= 55, H <= 45)
    # =========================================================================
    x_vss_w = -0.20
    x_vss_e = grid(max(x_r0_end, x_r1_ne, x_r1_pe, cx_cdum + 5.75) + 0.35)
    x_vdd_e = grid(x_vss_e + 1.05)  # 1.05 - 0.54 = 0.51 >= 0.40 um (met3.3d clean!)

    c.rect("nwell", 0.10,  8.05,  grid(x_vdd_e + 0.45), 16.35)
    c.rect("nwell", 13.80, 31.60, grid(x_vdd_e + 0.45), grid(Y_VDD1 + 0.50))

    wire_rail(c, x_vss_w, x_vss_e, Y_VSS0, is_nwell=False)
    wire_rail(c, 0.55,    x_vdd_e, Y_VDD0, is_nwell=True)
    wire_rail(c, x_vss_w, x_vss_e, Y_VSS1, is_nwell=False)
    wire_rail(c, 14.20,   x_vdd_e, Y_VDD1, is_nwell=True)

    c.wire("metal3", [(x_vss_w, Y_VSS0), (x_vss_w, Y_VSS1)], 0.54)
    for yv in (Y_VSS0, Y_VSS1):
        c.via1(x_vss_w, yv); c.via2(x_vss_w, yv)
    c.wire("metal3", [(x_vss_e, Y_VSS0), (x_vss_e, cdum_m3p[1])], 0.54)
    for yv in (Y_VSS0, Y_VSS1):
        c.via1(x_vss_e, yv); c.via2(x_vss_e, yv)
    c.wire("metal3", [cdum_m3p, (x_vss_e, cdum_m3p[1])], 0.54)

    c.wire("metal3", [(x_vdd_e, Y_VDD0), (x_vdd_e, Y_VDD1)], 0.54)
    for yv in (Y_VDD0, Y_VDD1):
        c.via1(x_vdd_e, yv); c.via2(x_vdd_e, yv)

    for k, pname in enumerate(("up", "up_b", "dn", "dn_b", "cp_en")):
        c.pad("metal2", 0.30, ch0[k], 0.36)
        c.port(pname, "metal2", 0.30, ch0[k])
    c.port("ibias",    "metal4", x_ib_m4, 0.70)
    c.port("icp_sel0", "metal4", x_s0,    0.70)
    c.port("icp_sel1", "metal4", x_s1,    0.70)
    c.port("vctrl",    "metal4", x_vctrl_m4, grid(Y_VDD1 - 0.10))
    c.pad("metal3", x_vdd_e, Y_VDD0, 0.60)
    c.pad("metal3", x_vss_w, Y_VSS0, 0.60)
    c.port("vdd",      "metal3", x_vdd_e, Y_VDD0)
    c.port("vss",      "metal3", x_vss_w, Y_VSS0)

    lbl_by_name = {nm: (ly, px, py, nm) for ly, px, py, nm in c.labels}
    c.labels = [lbl_by_name[nm] for nm in EXPECTED_PORTS]

    assert "metal5" not in c.rects and "via4" not in c.rects and "mimcap2" not in c.rects, "M5 must be 0%!"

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
    res = build_cp_5g_prog(out, args.install_dir)
    sys.exit(0 if res["drc_total"] == 0 and res["lvs_ok"] else 1)


if __name__ == "__main__":
    main()
