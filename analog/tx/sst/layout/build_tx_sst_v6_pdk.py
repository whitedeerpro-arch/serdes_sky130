#!/usr/bin/env python3
"""Master SKY130A PDK Physical Layout Builder & Signoff Suite for TX v6 5.0 Gb/s Full-Swing Variable-Swing SST.

Champion Architecture (`T3+`):
  - Mode-Gated Transmission-Gate (`pfet_01v8_lvt || nfet_01v8_lvt`) Pull-Up SST (`400 / 600 / 800 / 1000 mVppd`)
  - Constant-Beta Zero-Current 4-Tap `Vref` MUX Programmable PMOS-Pass LDO (`sst_vdrv_ldo_v6_pdk`)
  - Exact 5.0 Gb/s Zero-Stacked-PMOS Pre-Driver + Verbatim Signed-Off `serdes_tx_sst_serializer16_pdk`
  - True Hi-Z Electrical Idle (`tx_ei`) + 0 / -3.5 / -6.0 dB 2-Tap FFE

Strictly isolated under `analog/tx/sst/layout/variants/v6_pdk/`; never modifies v4/v5 files!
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
    R_2P85,
    R_1P41,
    W_M1,
    W_M2,
    W_M3,
    W_M4,
    grid,
    poly_cont_pad,
    viali_pad,
    via2_clean,
    via3_pad,
    via3_array,
    via4_array,
    via34_pillar,
    locali_v,
    locali_h,
    draw_tap_h,
    place_stacked_mim,
)
import sst_analog_blocks as sab  # noqa: E402
import sst_cmos_cells as scc  # noqa: E402
import build_tx_sst_v4_pdk as v4b  # noqa: E402
import build_tx_sst_v5_pdk as v5b  # noqa: E402

VARIANT_DIR = HERE / "variants" / "v6_pdk"
RESULTS_DIR = slc.REPO / "results" / "layout" / "tx_sst_v6_pdk"

# Compact 3-row slice CMOS RowSpec (exact 3.000 um M1 channel matching scc.RowSpec; H = 9.200 um)
ROW_SLICE = scc.RowSpec(
    y_vss=0.000,
    y_n_top=2.600,
    y_p_bot=5.600,
    y_vdd=9.200,
    nwell_y1=5.100,
    nwell_y2=9.800,
)

SLICE_V6_PITCH_X = 15.600
SLICE_V6_HALF_X = 7.800


# ---------------------------------------------------------------------------
# Isolated v6_5g Flattened SPICE LVS Reference Generator
# ---------------------------------------------------------------------------

def generate_ref_spice_v6(
    top_src_subckt: str,
    top_out_subckt: str,
    out_path: Path,
    param_overrides: dict[str, float] | None = None,
) -> list[str]:
    """Flatten v6 SPICE hierarchy (sky130_primitives + v5 shared + v6 driver/top)."""
    subckts = slc._parse_spice_subckts([
        slc.COMMON_SPICE_DIR / "sky130_primitives.spice",
        slc.SPICE_DIR / "tx_sst_driver_5g.spice",
        slc.SPICE_DIR / "tx_sst_serializer16_5g.spice",
        slc.SPICE_DIR / "tx_sst_driver_5g_v6.spice",
        slc.SPICE_DIR / "tx_sst_top_5g_v6.spice",
    ])
    if top_src_subckt not in subckts:
        raise KeyError(f"Unknown subckt {top_src_subckt}")

    top_def = subckts[top_src_subckt]
    top_ports = list(top_def["ports"])
    lines: list[str] = [
        f"* Exact flattened LVS reference netlist for {top_out_subckt}",
        f"* Source subckt: {top_src_subckt} (v6_5g T3+ variable-swing TG SST)",
        f".subckt {top_out_subckt} " + " ".join(top_ports),
    ]
    dev_idx = 0

    def expand(sub_name: str, port_map: dict[str, str], env: dict[str, float], prefix: str) -> None:
        nonlocal dev_idx
        sdef = subckts[sub_name]
        local_env = {k: slc._eval_expr(v, env) for k, v in sdef["defaults"].items()}
        local_env.update(env)

        for inst_name, conns, model, ov in sdef["insts"]:
            mapped_conns = [port_map.get(c, f"{prefix}_{c}") for c in conns]
            child_env = {k: slc._eval_expr(v, local_env) for k, v in ov.items()}
            if model.startswith("sky130_fd_pr__"):
                dev_idx += 1
                p_strs = []
                if "nfet" in model or "pfet" in model:
                    p_strs.append(f"w={slc._fmt_num(child_env['w'])}")
                    p_strs.append(f"l={slc._fmt_num(child_env['l'])}")
                elif "res_high_po_" in model:
                    p_strs.append(f"l={slc._fmt_num(child_env['l'])}")
                elif "cap_mim_" in model:
                    p_strs.append(f"w={slc._fmt_num(child_env['w'])}")
                    p_strs.append(f"l={slc._fmt_num(child_env['l'])}")
                else:
                    for k, v in sorted(child_env.items()):
                        p_strs.append(f"{k}={slc._fmt_num(v)}")
                lines.append(f"X{dev_idx} " + " ".join(mapped_conns) + f" {model} " + " ".join(p_strs))
            elif model in subckts:
                cdef = subckts[model]
                if len(mapped_conns) != len(cdef["ports"]):
                    raise ValueError(f"Port count mismatch calling {model}: {len(mapped_conns)} != {len(cdef['ports'])}")
                cmap = dict(zip(cdef["ports"], mapped_conns))
                expand(model, cmap, child_env, f"{prefix}_{inst_name}")
            else:
                raise KeyError(f"Unknown model {model} inside {sub_name}")

    init_env = {k: slc._eval_expr(v, {}) for k, v in top_def["defaults"].items()}
    if param_overrides:
        init_env.update(param_overrides)
    expand(top_src_subckt, {p: p for p in top_ports}, init_env, "t")
    lines.append(f".ends {top_out_subckt}")
    lines.append("")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines))
    return top_ports


# ---------------------------------------------------------------------------
# 1. Tileable Mode-Gated TG (LVT-P || LVT-N) SST Unit Slice (`sst_slice_unit_v6_pdk`)
# ---------------------------------------------------------------------------

def build_sst_slice_unit_v6(cache: PdkCache, add_ports: bool = True) -> tuple[Cell, dict]:
    """Build tileable 11.20 um-pitch Mode-Gated TG SST Unit Slice (`sst_slice_unit_v6_pdk`).

    100% M5-free leaf cell, 100% left-right mirror-symmetric (`pad_p` left / `pad_n` right):
      - Band 0  (y ~ -6.2..+5.5):   Matched `res_high_po_2p85 l=5.20` (nx=2, guard=1) + `pad_p`/`pad_n` M4 buses
      - Band 1A (y ~  6.2..11.0):   Power LVT-NMOS (`Xpup_n 5.0/0.15 nf=2`, `Xpdp 4.0/0.15 nf=2`) + `VSS_PWR` M1/M3
      - Band 1B (y ~ 11.8..18.5):   `VDRV` M4 bus + `VDRV` N-well + Power LVT-PMOS (`Xpup_p 16.0/0.35 nf=4`)
      - Band 2  (y ~ 20.4..45.6):   3 mirrored `ROW_SLICE` CMOS rows (`H=8.4 um` each, 2 gates per half-width)
                                    + `din_p`/`din_n` M3 buses + `en`/`en_p` North M4 pins!
    """
    c = Cell()
    hx = SLICE_V6_HALF_X  # 5.600

    # --- Band 0: Matched high-poly 2.85 um resistors (l = 5.20) ---
    res2 = cache.device(R_2P85, dict(l=5.20, nx=2, m=1, guard=1))
    r1_0 = res2.pins("R1_0")[0]   # left top -> swp
    r2_0 = res2.pins("R2_0")[0]   # left bot -> pad_p
    r1_1 = res2.pins("R1_1")[0]   # right top -> swn
    r2_1 = res2.pins("R2_1")[0]   # right bot -> pad_n
    r_bb = res2.bbox()            # (x1, y1, x2, y2)
    y_res_bot = grid(r_bb[1])
    y_res_top = grid(r_bb[3])
    res2.labels.clear()
    c.include(res2, dx=0.0, dy=0.0)

    y_pad_p = grid(r2_0[1] + 1.180)
    y_pad_n = grid(r2_1[1] - 1.180)
    c.rect("metal4", -hx, grid(y_pad_p - 0.400), +hx, grid(y_pad_p + 0.400))
    c.rect("metal4", -hx, grid(y_pad_n - 0.400), +hx, grid(y_pad_n + 0.400))

    for pt, yp in ((r2_0, y_pad_p), (r2_1, y_pad_n)):
        xp, y0 = grid(pt[0]), grid(pt[1])
        c.via1(xp, y0)
        c.wire("metal2", [(xp, y0), (xp, yp)], 0.440)
        via2_clean(c, xp, yp)
        via3_pad(c, xp, yp)

    # --- Band 1A: Power LVT-NMOS (`Xpup_n` outer, `Xpdp` inner) + `VSS_PWR` ---
    y_vss_pwr = grid(y_res_top + 0.900)
    y_n_pwr = grid(y_vss_pwr + 2.600)
    y_vdrv_bar = grid(y_n_pwr + 2.550)   # N-well tap + M4 VDRV bus BETWEEN Band 1A (NMOS) & Band 1B (PMOS)!
    y_p_pwr = grid(y_vdrv_bar + 3.050)   # Xpup_p (w_f=4.0 -> y in [y_p_pwr-2.0 .. y_p_pwr+2.0])

    # Continuous pwell spanning resistors + Band 1A NMOS (stops >= 0.40 below VDRV N-well!)
    y_vdrv_nw1 = grid(y_vdrv_bar - 0.550)
    y_vdrv_nw2 = grid(y_p_pwr + 2.550)
    c.rect("pwell", -hx, grid(y_res_bot - 0.100), +hx, y_vdrv_nw1)

    draw_tap_h(c, "psubdiff", -hx, +hx, y_vss_pwr, half_w=0.220)
    c.rect("metal1", -hx, grid(y_vss_pwr - 0.250), +hx, grid(y_vss_pwr + 0.250))
    c.rect("metal3", -hx, grid(y_vss_pwr - 0.500), +hx, grid(y_vss_pwr + 0.500))
    y_res_grd = grid(y_res_top - 0.200)
    for tx in (-4.400, 0.000, +4.400):
        viali_pad(c, tx, y_vss_pwr)
        c.via1(tx, y_vss_pwr)
        via2_clean(c, tx, y_vss_pwr)
        c.rect("psubdiff", grid(tx - 0.180), y_res_grd, grid(tx + 0.180), y_vss_pwr)
        locali_v(c, tx, y_res_grd, y_vss_pwr)
        viali_pad(c, tx, y_res_grd)
        c.wire("metal1", [(tx, y_res_grd), (tx, y_vss_pwr)], 0.340)

    # Power LVT-NMOS: Xpup_n (w=5.0, nf=2 -> w_f=2.50), Xpdp (w=4.0, nf=2 -> w_f=2.00)
    m_pun, inf_pun = cache.build_mos(N_LVT, 2.50, 0.15, 2, y_n_pwr, False)
    m_pdn, inf_pdn = cache.build_mos(N_LVT, 2.00, 0.15, 2, y_n_pwr, False)
    cx_pun_l, cx_pdp_l = -3.600, -1.350
    cx_pdn_r, cx_pun_r = +1.350, +3.600
    for cx_m, m_c in ((cx_pun_l, m_pun), (cx_pdp_l, m_pdn), (cx_pdn_r, m_pdn), (cx_pun_r, m_pun)):
        c.include(m_c, dx=cx_m)

    # --- Band 1B: Dedicated VDRV N-Well + Power LVT-PMOS (`Xpup_p / Xpun_p`: 16.0/0.35 nf=4 -> w_f=4.00) ---
    c.rect("nwell", -hx, y_vdrv_nw1, +hx, y_vdrv_nw2)
    draw_tap_h(c, "nsubdiff", grid(-hx + 0.200), grid(+hx - 0.200), y_vdrv_bar, half_w=0.180)
    c.rect("metal1", -hx, grid(y_vdrv_bar - 0.260), +hx, grid(y_vdrv_bar + 0.260))
    c.rect("metal4", -hx, grid(y_vdrv_bar - 0.650), +hx, grid(y_vdrv_bar + 0.650))
    # Place VDRV via stacks cleanly clear of Xpup_p M2 drain drops (+-1.96, +-3.24) AND xt_un (+-5.40, >= 0.85 um pitch!)
    for tx in (-4.450, -2.600, +2.600, +4.450):
        viali_pad(c, tx, y_vdrv_bar)
        c.via1(tx, y_vdrv_bar)
        via2_clean(c, tx, y_vdrv_bar)
        via3_pad(c, tx, y_vdrv_bar)

    m_pup, inf_pup = cache.build_mos(P_LVT, 4.00, 0.35, 4, y_p_pwr, True)
    cx_pup_l, cx_pup_r = -2.600, +2.600
    c.include(m_pup, dx=cx_pup_l)
    c.include(m_pup, dx=cx_pup_r)

    # Wire Band 1A + Band 1B power & switch nodes (`vdrv`, `vss`, `swp/swn`) cleanly with ZERO crossings!
    y_sw = grid(y_vss_pwr + 0.850)
    y_pup_d = grid(y_p_pwr + 2.300)  # Top of Xpup_p drains (clear of VDRV bar at bottom!)
    for sgn, cx_un, cx_dn, cx_up, r1_pt in (
        (-1, cx_pun_l, cx_pdp_l, cx_pup_l, r1_0),
        (+1, cx_pun_r, cx_pdn_r, cx_pup_r, r1_1),
    ):
        # 1) Xpup_n outer sources -> straight UP to VDRV M1 bar at y_vdrv_bar (join on M1; avoid mcon.2 clash w/ Xpup_p!)
        for sx in inf_pun["s_xs"]:
            xs = grid(cx_un + sx)
            viali_pad(c, xs, grid(y_n_pwr + 0.70))
            c.wire("metal1", [(xs, grid(y_n_pwr + 0.70)), (xs, y_vdrv_bar)], 0.220)

        # 2) Xpdp outer sources -> straight DOWN to VSS_PWR M1 bar at y_vss_pwr
        for sx in inf_pdn["s_xs"]:
            xs = grid(cx_dn + sx)
            locali_v(c, xs, y_vss_pwr, inf_pdn["c_y1"] + 0.060)
            for vy in (y_vss_pwr, grid(y_n_pwr + 0.65)):
                viali_pad(c, xs, vy)
            c.wire("metal1", [(xs, y_vss_pwr), (xs, grid(y_n_pwr + 0.65))], 0.220)

        # 3) Xpup_p sources (3 fingers: s_xs) -> straight DOWN to VDRV M1 bar at y_vdrv_bar!
        for sx in inf_pup["s_xs"]:
            xs = grid(cx_up + sx)
            locali_v(c, xs, y_vdrv_bar, inf_pup["c_y1"] + 0.060)
            for vy in (y_vdrv_bar, grid(y_p_pwr - 1.40), grid(y_p_pwr + 1.40)):
                viali_pad(c, xs, vy)
            c.wire("metal1", [(xs, y_vdrv_bar), (xs, grid(y_p_pwr + 1.40))], 0.220)

        # 4) sw node: join Xpup_n.d (center) + Xpdp.d (center) + r1_pt (M2) + Xpup_p.d (2 fingers on M2)!
        x_un_d = grid(cx_un + inf_pun["d_xs"][0])
        x_dn_d = grid(cx_dn + inf_pdn["d_xs"][0])
        rx, ry = grid(r1_pt[0]), grid(r1_pt[1])

        for xd, cy1 in ((x_un_d, inf_pun["c_y1"]), (x_dn_d, inf_pdn["c_y1"])):
            locali_v(c, xd, y_sw, cy1 + 0.060)
            viali_pad(c, xd, y_sw)
            viali_pad(c, xd, grid(y_n_pwr - 0.55))
            c.wire("metal1", [(xd, y_sw), (xd, grid(y_n_pwr - 0.55))], 0.220)
            c.via1(xd, y_sw)
        c.wire("metal2", sorted([(x_un_d, y_sw), (x_dn_d, y_sw)], key=lambda p: p[0]), 0.440)
        c.via1(rx, ry)
        c.wire("metal2", [(rx, ry), (rx, y_sw)], 0.500)

        for dx_l in inf_pup["d_xs"]:
            xdp = grid(cx_up + dx_l)
            for vy in (grid(y_p_pwr - 0.65), grid(y_p_pwr + 0.65)):
                viali_pad(c, xdp, vy)
            c.wire("metal1", [(xdp, grid(y_p_pwr - 0.65)), (xdp, grid(y_p_pwr + 0.65))], 0.220)
            c.via1(xdp, grid(y_p_pwr - 0.65))
            c.via1(xdp, grid(y_p_pwr + 0.65))
            c.wire("metal2", [(xdp, y_sw), (xdp, grid(y_p_pwr + 0.65))], 0.280)

    # Power FET gate contacts (all exiting cleanly to M3/M4 router in Band 2!):
    # - Xpup_p gate (`gp_b` / `gn_b`): poly bar at NORTH of Xpup_p (`y_g_pup = y_p_pwr + 2.35`) -> M1 tap!
    # - Xpup_n gate (`gp_n` / `gn_n`) & Xpdp gate (`gnp` / `gnn`): poly bar at SOUTH/NORTH of Band 1A!
    #   Put Xpup_n gate tap at `x = +-4.55, y = y_n_pwr + 1.55` (clear of VDRV bar at +2.55!) -> M3 straight up!
    #   Put Xpdp gate tap at `x = +-0.50, y = y_n_pwr + 1.55` -> M3 straight up!
    y_g_n = grid(y_n_pwr + 1.550)
    y_g_p = grid(y_p_pwr + 2.400)
    pwr_gate_pins: dict[str, tuple[float, float, str]] = {}

    for sgn, cx_un, cx_dn, cx_up, nm_pb, nm_pn, nm_pd in (
        (-1, cx_pun_l, cx_pdp_l, cx_pup_l, "gp_b", "gp_n", "gnp"),
        (+1, cx_pun_r, cx_pdn_r, cx_pup_r, "gn_b", "gn_n", "gnn"),
    ):
        # Xpup_p gate bar north of active
        gxs_p = [grid(cx_up + g) for g in inf_pup["g_xs"]]
        for gx in gxs_p:
            c.rect("poly", grid(gx - 0.175), grid(y_p_pwr + 1.95), grid(gx + 0.175), grid(y_g_p + 0.170))
        c.rect("poly", grid(min(gxs_p) - 0.175), grid(y_g_p - 0.170), grid(max(gxs_p) + 0.175), grid(y_g_p + 0.170))
        xt_p = grid(cx_up)
        poly_cont_pad(c, xt_p, y_g_p)
        viali_pad(c, xt_p, y_g_p)
        pwr_gate_pins[nm_pb] = (xt_p, y_g_p, "metal1")

        # Xpup_n gate bar north of active -> tap outward at x = sgn * 5.40 (clear of VDRV +-4.85 & VSS tie -6.05!)
        gxs_un = [grid(cx_un + g) for g in inf_pun["g_xs"]]
        xt_un = grid(sgn * 5.400)
        for gx in gxs_un:
            c.rect("poly", grid(gx - 0.075), grid(y_n_pwr + 1.20), grid(gx + 0.075), grid(y_g_n + 0.170))
        all_x_un = gxs_un + [xt_un]
        c.rect("poly", grid(min(all_x_un) - 0.075), grid(y_g_n - 0.170), grid(max(all_x_un) + 0.075), grid(y_g_n + 0.170))
        poly_cont_pad(c, xt_un, y_g_n)
        viali_pad(c, xt_un, y_g_n)
        c.via1(xt_un, y_g_n)
        via2_clean(c, xt_un, y_g_n)
        c.wire("metal3", [(xt_un, y_g_n), (xt_un, y_g_p)], 0.340)
        pwr_gate_pins[nm_pn] = (xt_un, y_g_p, "metal3")

        # Xpdp gate bar north of active -> tap at x = sgn * 1.15
        gxs_dn = [grid(cx_dn + g) for g in inf_pdn["g_xs"]]
        xt_dn = grid(sgn * 1.150)
        for gx in gxs_dn:
            c.rect("poly", grid(gx - 0.075), grid(y_n_pwr + 0.95), grid(gx + 0.075), grid(y_g_n + 0.170))
        all_x_dn = gxs_dn + [xt_dn]
        c.rect("poly", grid(min(all_x_dn) - 0.075), grid(y_g_n - 0.170), grid(max(all_x_dn) + 0.075), grid(y_g_n + 0.170))
        poly_cont_pad(c, xt_dn, y_g_n)
        viali_pad(c, xt_dn, y_g_n)
        c.via1(xt_dn, y_g_n)
        via2_clean(c, xt_dn, y_g_n)
        c.wire("metal3", [(xt_dn, y_g_n), (xt_dn, y_g_p)], 0.340)
        pwr_gate_pins[nm_pd] = (xt_dn, y_g_p, "metal3")

    # --- Band 2: 3 Mirrored `ROW_SLICE` CMOS Rows (H = 8.400 um each) ---
    # Row 1 (R0): y = [y_b2_0 .. y_b2_0 + 8.4]  (VSS bottom, VDD top)   -> Xgp_b, Xgnp  (+ mirror)
    # Row 2 (MX): y = [y_b2_0 + 16.8 .. +8.4]   (VDD bottom, VSS top)   -> Xgp_n, Xd1p  (+ mirror)
    # Row 3 (R0): y = [y_b2_0 + 16.8 .. +25.2]  (VSS bottom, VDD top)   -> Xu1p,  Xun1p (+ mirror)
    row = ROW_SLICE
    H = row.height  # 8.400
    y_b2_0 = grid(y_g_p + 1.500)   # >= 1.50 um clear above VDRV N-well & gp_b poly!
    y_b2_1 = grid(y_b2_0 + 2.0 * H)
    y_b2_2 = y_b2_1
    y_b2_top = grid(y_b2_0 + 3.0 * H)

    # Continuous pwell over Band 2 (starts strictly above VDRV N-well!)
    c.rect("pwell", -hx, grid(y_b2_0 - 0.500), +hx, grid(y_b2_top + 0.600))

    all_nets: dict[str, list[tuple[float, float, str]]] = {k: [v] for k, v in pwr_gate_pins.items()}

    def add_half_rows(mirror_x: bool) -> None:
        # mirror_x=True maps positive local x -> negative world x (LEFT = pad_p!)
        sfx = "p" if mirror_x else "n"
        din_same = "din_p" if mirror_x else "din_n"
        din_opp  = "din_n" if mirror_x else "din_p"
        nm_pb = "gp_b" if mirror_x else "gn_b"
        nm_pn = "gp_n" if mirror_x else "gn_n"
        nm_pd = "gnp"  if mirror_x else "gnn"

        # Half-row builder starting from x = 0.350 outward toward +hx (or mirrored to -hx!)
        def place_r(r_cell: Cell, r_pins: dict[str, list[tuple[float, float, str]]], y_vss_w: float, mir_y: bool):
            mapped = v5b._add_row_transformed(c, r_cell, r_pins, 0.0, y_vss_w, mirror_y=mir_y, mirror_x=mirror_x)
            for net, pts in mapped.items():
                all_nets.setdefault(net, []).extend(pts)

        # Mini-Row 1: Xu1p (INV 1.0/2.8) -> 0-via M1 `u1` -> Xgp_b (NAND2 3.4/5.8 nf=2/2)
        y2_loc = row.y_tracks[2]
        r1 = Cell(); p1: dict[str, list[tuple[float, float, str]]] = {}
        x = 0.250
        u_u1, x = scc.place_inv(r1, cache, row, x, 1.0, 2.8, 1, 1, gap_l=0.450, trk_g=2)
        u_gb, x = scc.place_nand2(r1, cache, row, x, 3.4, 5.8, 2, 2, gap_l=0.680, trk_a=2, trk_b=4)
        r1.wire("metal1", [(u_u1["y_col_x"], y2_loc), u_gb["a"]], W_M1)
        assert x <= hx - 0.30, f"Row1 overflow: {x} > {hx - 0.30}"
        p1.setdefault(din_opp, []).append((*u_u1["a"], "metal1"))
        p1.setdefault("en_p",  []).append((*u_gb["b"], "metal1"))
        p1.setdefault(nm_pb,   []).append((*u_gb["y"], "metal1"))
        place_r(r1, p1, y_b2_0, False)

        # Mini-Row 2 (MX): Xd1p (NAND2 1.2/2.4) -> 0-via M1 `d1` -> Xgnp (INV 2.0/4.8 nf=1/2)
        # Note: x=0.250 aligns d1.a collinearly with u1.a (SAME NET din_opp!) & keeps gn.y clean!
        r2 = Cell(); p2: dict[str, list[tuple[float, float, str]]] = {}
        x = 0.250
        u_d1, x = scc.place_nand2(r2, cache, row, x, 1.2, 2.4, 1, 1, gap_l=0.450, trk_a=1, trk_b=3)
        u_gn, x = scc.place_inv(r2, cache, row, x, 2.0, 4.8, 1, 2, gap_l=0.450, trk_g=2)
        r2.wire("metal1", [(u_d1["y_col_x"], y2_loc), u_gn["a"]], W_M1)
        assert x <= hx - 0.30, f"Row2 overflow: {x} > {hx - 0.30}"
        p2.setdefault(din_opp, []).append((*u_d1["a"], "metal1"))
        p2.setdefault("en",    []).append((*u_d1["b"], "metal1"))
        p2.setdefault(nm_pd,   []).append((*u_gn["y"], "metal1"))
        place_r(r2, p2, y_b2_1, True)

        # Mini-Row 3 (R0): Xun1p (NAND2 1.2/2.6) -> 0-via M1 `un1` -> Xgp_n (INV 2.2/5.6 nf=1/2)
        r3 = Cell(); p3: dict[str, list[tuple[float, float, str]]] = {}
        x = 1.250
        u_un1, x = scc.place_nand2(r3, cache, row, x, 1.2, 2.6, 1, 1, gap_l=0.450, trk_a=1, trk_b=3)
        u_pn,  x = scc.place_inv(r3, cache, row, x, 2.2, 5.6, 1, 2, gap_l=0.680, trk_g=2)
        r3.wire("metal1", [(u_un1["y_col_x"], y2_loc), u_pn["a"]], W_M1)
        assert x <= hx - 0.30, f"Row3 overflow: {x} > {hx - 0.30}"
        p3.setdefault(din_same, []).append((*u_un1["a"], "metal1"))
        p3.setdefault("en",     []).append((*u_un1["b"], "metal1"))
        p3.setdefault(nm_pn,    []).append((*u_pn["y"],  "metal1"))
        place_r(r3, p3, y_b2_2, False)

    add_half_rows(mirror_x=True)   # Left half  -> pad_p
    add_half_rows(mirror_x=False)  # Right half -> pad_n

    # Finish continuous Band 2 VSS / VDD rails & N-wells across [-hx, +hx]
    vss_b2_ys = [y_b2_0, y_b2_1]
    vdd_b2_ys = [grid(y_b2_0 + H), y_b2_top]
    # Shared middle N-well (Row 1 + Row 2) and top N-well (Row 3)
    c.rect("nwell", -hx, grid(y_b2_0 + row.nwell_y1), +hx, grid(y_b2_1 - row.nwell_y1))
    c.rect("nwell", -hx, grid(y_b2_2 + row.nwell_y1), +hx, grid(y_b2_top + 0.600))
    for yv in vss_b2_ys:
        draw_tap_h(c, "psubdiff", -hx, +hx, yv, half_w=0.175)
        c.rect("metal1", -hx, grid(yv - 0.240), +hx, grid(yv + 0.240))
        c.rect("metal3", -hx, grid(yv - 0.300), +hx, grid(yv + 0.300))
        for tx in (-4.400, 0.000, +4.400):
            viali_pad(c, tx, yv); c.via1(tx, yv); via2_clean(c, tx, yv)
    for yv in vdd_b2_ys:
        draw_tap_h(c, "nsubdiff", grid(-hx + 0.200), grid(+hx - 0.200), yv, half_w=0.175)
        c.rect("metal1", -hx, grid(yv - 0.240), +hx, grid(yv + 0.240))
        c.rect("metal3", -hx, grid(yv - 0.360), +hx, grid(yv + 0.360))
        # Omit x=0.000 via1/via2 on VDD so vertical M2 VSS spine at x=0.000 passes cleanly!
        for tx in (-4.800, +4.800):
            viali_pad(c, tx, yv); c.via1(tx, yv); via2_clean(c, tx, yv)
        viali_pad(c, 0.000, yv)

    # Vertical M3 VSS spine at x = 0.000 tying Band 1A VSS -> Band 2 VSS_0 -> Band 2 VSS_1
    # (Notice x=0.000 is clean all the way from y_vss_pwr up to y_b2_1; VDRV uses M1+M4, only M3 pad at (0,y_vdrv_bar)!)
    # Avoid (0, y_vdrv_bar): place Band 1A->Band 2 VSS strap at x = 0.000 ONLY above y_b2_0, and tie y_vss_pwr <-> y_b2_0 on M3 at x = -5.250? No, keep x = +-5.15 clear of VDRV M3 at +-4.40!
    # Even cleaner: remove M3 pad at x=0.000 on VDRV (4 via3 pads at -4.4/-2.6/+2.6/+4.4 already give <0.2 Ohm!) so x=0.000 M3 VSS runs DEAD STRAIGHT from y_vss_pwr to y_b2_1!
    # Vertical M2 VSS spine at x = -6.050 & VDD spine at x = +6.050 (100% clear of Band-2 M2 & ALL M3 tracks!)
    x_vss_tie = -6.050
    x_vdd_tie = +6.050
    c.wire("metal2", [(x_vss_tie, y_vss_pwr), (x_vss_tie, y_b2_1)], 0.400)
    for yv in [y_vss_pwr] + vss_b2_ys:
        viali_pad(c, x_vss_tie, yv); c.via1(x_vss_tie, yv)
    c.wire("metal2", [(x_vdd_tie, vdd_b2_ys[0]), (x_vdd_tie, vdd_b2_ys[1])], 0.400)
    for yv in vdd_b2_ys:
        viali_pad(c, x_vdd_tie, yv); c.via1(x_vdd_tie, yv)

    # Wide-spaced low-Miller differential din_p / din_n M3 buses (0.30 um width, 1.40 um pitch -> 1.10 um gap!)
    y_din_p = grid(y_b2_top + 1.000)
    y_din_n = grid(y_b2_top + 2.400)
    y_en_port = grid(y_b2_top + 3.300)
    c.rect("metal3", -hx, grid(y_din_p - 0.150), +hx, grid(y_din_p + 0.150))
    c.rect("metal3", -hx, grid(y_din_n - 0.150), +hx, grid(y_din_n + 0.150))
    all_nets.setdefault("din_p", []).append((+0.540, y_din_p, "metal3"))
    all_nets.setdefault("din_n", []).append((-0.540, y_din_n, "metal3"))
    x_en_pin, x_enp_pin = -1.950, +3.880
    all_nets.setdefault("en",   []).append((x_en_pin,  y_en_port, "metal4"))
    all_nets.setdefault("en_p", []).append((x_enp_pin, y_en_port, "metal4"))

    raw_tracks = [grid(y_g_p + 0.800 * k) for k in range(int((y_b2_top - y_g_p) / 0.800) + 1)]
    excl_ys = vss_b2_ys + vdd_b2_ys + [y_din_p, y_din_n]
    m3_tracks = [yt for yt in raw_tracks if all(abs(yt - ey) >= 0.720 for ey in excl_ys)]
    router = ManhattanRouter(m3_tracks, m4_min_pitch=0.860)
    router.pre_register_nets(all_nets)
    for net_name, plist in sorted(all_nets.items(), key=lambda kv: len(kv[1])):
        router.route_net(c, net_name, plist)

    # Remove the redundant M3 pad at (0, y_vdrv_bar) — actually let's NOT draw it above!
    # (Wait: we drew via3_pad at tx=0.000 on y_vdrv_bar above -> remove 0.000 from that loop!)

    if add_ports:
        c.port("din_p", "metal3", -hx, y_din_p)
        c.port("din_n", "metal3", -hx, y_din_n)
        c.port("en",    "metal4", x_en_pin,  y_en_port)
        c.port("en_p",  "metal4", x_enp_pin, y_en_port)
        c.port("pad_p", "metal4", +hx, y_pad_p)
        c.port("pad_n", "metal4", +hx, y_pad_n)
        c.port("vdrv",  "metal4", -hx, y_vdrv_bar)
        c.port("vdd",   "metal3", -hx, vdd_b2_ys[-1])
        c.port("vss",   "metal3", -hx, y_vss_pwr)

    return c, {
        "pitch_x": SLICE_V6_PITCH_X,
        "half_x": hx,
        "y_pad_p": y_pad_p,
        "y_pad_n": y_pad_n,
        "y_vss_pwr": y_vss_pwr,
        "y_vdrv": y_vdrv_bar,
        "vss_b2_ys": vss_b2_ys,
        "vdd_b2_ys": vdd_b2_ys,
        "y_din_p": y_din_p,
        "y_din_n": y_din_n,
        "y_en_port": y_en_port,
        "x_en_pin": x_en_pin,
        "x_enp_pin": x_enp_pin,
        "y_vdrv_nw1": y_vdrv_nw1,
        "y_vdrv_nw2": y_vdrv_nw2,
        "y_b2_0": y_b2_0,
        "y_b2_1": y_b2_1,
        "y_b2_top": y_b2_top,
    }


# ---------------------------------------------------------------------------
# 2. Programmable 4-Level Constant-Beta PMOS-Pass V_drv LDO (`sst_vdrv_ldo_v6_pdk`)
# ---------------------------------------------------------------------------

def build_sst_vdrv_ldo_v6(cache: PdkCache, add_ports: bool = True) -> tuple[Cell, dict]:
    """Build Programmable 4-Level Constant-Beta PMOS-Pass V_drv LDO (`sst_vdrv_ldo_v6_pdk`).

    Exact schematic devices (`sst_vdrv_ldo_v6` in `tx_sst_driver_5g_v6.spice`):
      - West Bay (`x in [0..63], y in [0..96]`):
          * 6x 26.0x26.0 um stacked MIM1+MIM2 bypass cap (`Xc0..5`, ~28 pF)
          * 3D Under-MIM (`<= M2` only): all 10 `res_high_po_1p41` bars (`Xrt, Xrs3..1, Xrb0,
            Xrfb1/2, Xrb, Xrbld, Xrz`)
      - East Bay (`x in [67..126], y in [0..96]`):
          * South (`y=3..13`): 2-to-4 CMOS decoder (`Xis0/1, Xd00..11`) + 4x `Xsw00..11` LVT-NMOS MUX
          * Lower-Mid (`y=17..39`): 20x20 um stacked MIM1+MIM2 Miller cap (`Xcm1/2`)
          * Upper-Mid (`y=43..72`): Symmetrical PMOS-Input OTA (`Xn1..4`, ABBA `Xinp/Xinn`, `Xbp0/Xtail/Xp3/Xp4`)
          * North (`y=76..93`): Wide LVT-PMOS pass device `Xpass` (3x `10.0/0.35 nf=18` = `540/0.35 nf=54`!)
    """
    c = Cell()
    x_east_edge = 126.000
    x_vss_mid = 65.000
    y_vss_bot = 1.200
    y_vss_m5 = 1.500

    # --- Zone 1: West Bay — 6x 26.0x26.0 Stacked MIM1+MIM2 (~28 pF) ---
    mim_cd = place_stacked_mim(
        c, cache, side=26.0, cols=2, rows=3,
        dx_c=32.800, dy_c=47.500,
        a_off=1.90, b3_off=1.90, b5_off=2.60,
        pillar_side="none",
    )
    yb3 = mim_cd["yb3"]

    # 3D Under-MIM resistors (all strictly <= M2, well clear of MIM M3-M5!)
    r_rt   = sab._place_res_1p41(c, cache, 68.30, dx=8.0,  dy=47.5)
    r_rfb1 = sab._place_res_1p41(c, cache, 56.00, dx=16.0, dy=47.5)
    r_rfb2 = sab._place_res_1p41(c, cache, 30.00, dx=24.0, dy=28.0)
    r_rbld = sab._place_res_1p41(c, cache, 20.00, dx=24.0, dy=72.0)
    r_rb   = sab._place_res_1p41(c, cache, 32.00, dx=32.0, dy=47.5)
    r_rb0  = sab._place_res_1p41(c, cache, 10.65, dx=41.0, dy=15.0)
    r_rs1  = sab._place_res_1p41(c, cache,  4.80, dx=41.0, dy=33.0)
    r_rs2  = sab._place_res_1p41(c, cache,  5.65, dx=41.0, dy=48.0)
    r_rs3  = sab._place_res_1p41(c, cache,  5.05, dx=41.0, dy=63.0)
    r_rz   = sab._place_res_1p41(c, cache, 12.00, dx=51.0, dy=28.0)

    # Bottom VSS buses (M1/M2/M3/M5 across full width [0 .. x_east_edge])
    c.rect("metal1", 0.000, grid(y_vss_bot - 0.350), x_east_edge, grid(y_vss_bot + 0.350))
    c.rect("metal2", 0.000, grid(y_vss_bot - 0.400), x_east_edge, grid(y_vss_bot + 0.400))
    c.rect("metal3", 0.000, grid(yb3 - 0.450), x_east_edge, grid(yb3 + 0.450))
    c.rect("metal5", 0.000, grid(y_vss_m5 - 1.100), x_east_edge, grid(y_vss_m5 + 1.100))
    for vx in (6.0, 12.0, 20.0, 28.0, 36.5, 45.5, 55.5, x_vss_mid, 84.0, 104.0, 122.0):
        c.via1(vx, y_vss_bot)
        c.wire("metal3", [(vx, y_vss_bot), (vx, yb3)], 0.700)
        via2_clean(c, vx, y_vss_bot)
    for px in (12.0, 36.0, 56.0, 118.0):
        via34_pillar(c, px, y_vss_m5, big=False)

    # Central VSS M3 spine (`x=65.0`) + M5 connection to `mim_cd` outer top plate `yb5`
    y_vss_mid_top = 78.000
    c.wire("metal3", [(x_vss_mid, y_vss_bot), (x_vss_mid, y_vss_mid_top)], 1.400)
    c.wire("metal5", [(mim_cd["b5_pts"][-1][0], mim_cd["yb5"]), (x_vss_mid, mim_cd["yb5"])], 1.600)
    c.wire("metal5", [(x_vss_mid, y_vss_m5), (x_vss_mid, mim_cd["yb5"])], 1.600)
    # Compact via3+via4 stitch at (65.0, 47.5) strictly inside [63.8..66.2] (>1.1 um clear of mim_cd right edge 62.625!)
    via3_array(c, x_vss_mid, 47.500, nx=2, ny=2)
    via4_array(c, x_vss_mid, 47.500, nx=1, ny=1)

    # --- ZERO-CROSSING RESISTOR-BAY ROUTING: ALL VERTICAL TRUNKS ON METAL1, ALL HORIZONTAL EXITS ON METAL2! ---
    def drop_m1_to_vss(pt: tuple[float, float], x_col: float) -> None:
        px, py = pt
        c.via1(px, py)
        c.wire("metal1", [(px, py), (x_col, py), (x_col, y_vss_bot)], 0.340)

    # Tie all 10 resistor bodies & grounded ends (`r_rfb2.R2`, `r_rb.R2`, `r_rb0.R2`, `r_rbld.R2`) to bottom M1 VSS!
    # Put r_rbld drop at x=26.800 (EAST of x=24.0) so it NEVER crosses vfb M1 (x=16..24 at y=43.9)!
    body_cols = [
        (r_rt,   5.600),
        (r_rfb1, 13.600),
        (r_rfb2, 21.600),
        (r_rbld, 26.800),
        (r_rb,   29.600),
        (r_rb0,  38.600),
        (r_rs1,  38.600),
        (r_rs2,  38.600),
        (r_rs3,  38.600),
        (r_rz,   48.600),
    ]
    for rinfo, x_col in body_cols:
        drop_m1_to_vss(rinfo["B"], x_col)
    for rinfo, x_col in ((r_rfb2, 21.600), (r_rbld, 26.800), (r_rb, 29.600), (r_rb0, 38.600)):
        drop_m1_to_vss(rinfo["R2"], x_col)

    # Wire Vbg reference ladder series chain:
    #   r_rt.R2 (8, 11.445) -> M1 down to y=5.4 -> M2 East (strictly below all B>=7.03!) to x=36.0 -> M1 up to r_rs3.R1 (41, 67.43)
    c.via1(*r_rt["R2"])
    c.wire("metal1", [r_rt["R2"], (11.200, r_rt["R2"][1]), (11.200, 5.400)], 0.340)
    c.via1(11.200, 5.400)
    c.wire("metal2", [(11.200, 5.400), (36.000, 5.400)], 0.340)
    c.via1(36.000, 5.400)
    c.wire("metal1", [(36.000, 5.400), (36.000, r_rs3["R1"][1]), r_rs3["R1"]], 0.340)
    c.via1(*r_rs3["R1"])
    # Series links on x=41.0 jog EAST to x=43.0 on M1 so they NEVER touch body tap B at (41.0, R2.y-0.74) or vfb M2!
    for r_hi, r_lo in ((r_rs3, r_rs2), (r_rs2, r_rs1), (r_rs1, r_rb0)):
        c.via1(*r_hi["R2"])
        c.via1(*r_lo["R1"])
        c.wire("metal1", [r_hi["R2"], (43.000, r_hi["R2"][1]), (43.000, r_lo["R1"][1]), r_lo["R1"]], 0.340)

    # Wire feedback divider node `vfb`: r_rfb1.R2 (16, 17.595) -> M1 vertical at x=19.2 -> r_rfb2.R1 (24, 43.905)
    c.via1(*r_rfb1["R2"])
    c.via1(*r_rfb2["R1"])
    c.wire("metal1", [r_rfb1["R2"], (19.200, r_rfb1["R2"][1]), (19.200, r_rfb2["R1"][1]), r_rfb2["R1"]], 0.340)

    # Export all 8 resistor-bay signals strictly horizontally on M2 (crossing ONLY M1 vertical drops -> ZERO shorts!)
    all_nets: dict[str, list[tuple[float, float, str]]] = {}

    def add_pt(net: str, pt: tuple[float, float], lyr: str = "metal2") -> None:
        all_nets.setdefault(net, []).append((grid(pt[0]), grid(pt[1]), lyr))

    def snap_trk(y: float) -> float:
        return grid(5.400 + 0.900 * round((y - 5.400) / 0.900))

    # 1. vr00: r_rb0.R1 (41, 22.23) -> M1 at x=45.0 down to y=16.2 (3.1 um below r_rz.B=19.355!) -> M2 East to 67.0
    y_vr00 = snap_trk(16.200)
    c.via1(*r_rb0["R1"])
    c.wire("metal1", [r_rb0["R1"], (45.000, r_rb0["R1"][1]), (45.000, y_vr00)], 0.340)
    c.via1(45.000, y_vr00)
    c.wire("metal2", [(45.000, y_vr00), (67.000, y_vr00)], 0.340)
    add_pt("vr00", (67.000, y_vr00), "metal2")

    # 2. vr01: r_rs1.R1 (41, 37.305) -> M1 at x=45.0 up to y=38.7 (2.8 um above r_rz.R1=35.905!) -> M2 East to 68.2
    y_vr01 = snap_trk(38.700)
    c.wire("metal1", [r_rs1["R1"], (45.000, r_rs1["R1"][1]), (45.000, y_vr01)], 0.340)
    c.via1(45.000, y_vr01)
    c.wire("metal2", [(45.000, y_vr01), (68.200, y_vr01)], 0.340)
    add_pt("vr01", (68.200, y_vr01), "metal2")

    # 3. vr10: r_rs2.R1 (41, 52.73) -> M1 at x=45.0 to y=53.1 -> M2 East to 67.0
    y_vr10 = snap_trk(53.100)
    c.wire("metal1", [r_rs2["R1"], (45.000, r_rs2["R1"][1]), (45.000, y_vr10)], 0.340)
    c.via1(45.000, y_vr10)
    c.wire("metal2", [(45.000, y_vr10), (67.000, y_vr10)], 0.340)
    add_pt("vr10", (67.000, y_vr10), "metal2")

    # 4. vr11: r_rs3.R1 (41, 67.43) -> M1 at x=45.0 up to y=70.2 -> M2 East to 68.2
    y_vr11 = snap_trk(70.200)
    c.wire("metal1", [r_rs3["R1"], (45.000, r_rs3["R1"][1]), (45.000, y_vr11)], 0.340)
    c.via1(45.000, y_vr11)
    c.wire("metal2", [(45.000, y_vr11), (68.200, y_vr11)], 0.340)
    add_pt("vr11", (68.200, y_vr11), "metal2")

    # 5. vfb: tap M1 vertical trunk at (19.2, 40.5) -> via1 -> M2 straight East to 67.0 (clear of ALL R1/R2/B!)
    y_vfb_e = snap_trk(40.500)
    c.via1(19.200, y_vfb_e)
    c.wire("metal2", [(19.200, y_vfb_e), (67.000, y_vfb_e)], 0.340)
    add_pt("vfb", (67.000, y_vfb_e), "metal2")

    # 6. vbp: r_rb.R1 (32, 65.405) -> M1 up to y=74.7 (above all x=41/51 resistors!) -> via1 -> M2 East to 68.2
    y_vbp_e = snap_trk(74.700)
    c.via1(*r_rb["R1"])
    c.wire("metal1", [r_rb["R1"], (34.400, r_rb["R1"][1]), (34.400, y_vbp_e)], 0.340)
    c.via1(34.400, y_vbp_e)
    c.wire("metal2", [(34.400, y_vbp_e), (68.200, y_vbp_e)], 0.340)
    add_pt("vbp", (68.200, y_vbp_e), "metal2")

    # 7. vg & cm1 from r_rz (x=51.0): R1=35.905 -> M1 to y=35.1 -> M2 East; R2=20.095 -> M1 to y=18.0 (2.2 um below u_sw.B=20.2!) -> M2 East!
    y_vg_e = snap_trk(35.100)
    c.via1(*r_rz["R1"])
    c.wire("metal1", [r_rz["R1"], (54.500, r_rz["R1"][1]), (54.500, y_vg_e)], 0.340)
    c.via1(54.500, y_vg_e)
    c.wire("metal2", [(54.500, y_vg_e), (67.000, y_vg_e)], 0.340)
    add_pt("vg", (67.000, y_vg_e), "metal2")

    y_cm1_e = snap_trk(18.000)
    c.via1(*r_rz["R2"])
    c.wire("metal1", [r_rz["R2"], (54.500, r_rz["R2"][1]), (54.500, y_cm1_e)], 0.340)
    c.via1(54.500, y_cm1_e)
    c.wire("metal2", [(54.500, y_cm1_e), (68.200, y_cm1_e)], 0.340)
    add_pt("cm1", (68.200, y_cm1_e), "metal2")

    # 8. vbg port exits straight West from r_rt.R1 (8.0, 83.555) to x=0.0 on M2!
    y_vbg = grid(r_rt["R1"][1])
    c.wire("metal2", [(0.000, y_vbg), r_rt["R1"]], 0.440)

    # 9. Tie r_rfb1.R1 (16, 77.405) & r_rbld.R1 (24, 83.905) up on M1 to y=87.5 -> via1 -> M2 East to x=68.0 -> VDRV!
    y_vdrv_r = 87.500
    for r_hi in (r_rfb1, r_rbld):
        c.via1(*r_hi["R1"])
        c.wire("metal1", [r_hi["R1"], (r_hi["R1"][0], y_vdrv_r)], 0.440)
        c.via1(r_hi["R1"][0], y_vdrv_r)
    c.wire("metal2", [(r_rfb1["R1"][0], y_vdrv_r), (68.000, y_vdrv_r)], 0.440)
    add_pt("vdrv_r", (68.000, y_vdrv_r), "metal2")

    # --- Zone 2: East-South (`y in [4.0..13.5], x in [69..124]`): 2-to-4 Decoder + 4x LVT-NMOS MUX Switches ---
    row_dec = scc.ROW_SER
    y_dec = 4.000
    dec_c = Cell()
    dec_p: dict[str, list[tuple[float, float, str]]] = {}
    xd = 0.0
    # Xis0, Xis1 (1.0/2.0)
    u_i0, xd = scc.place_inv(dec_c, cache, row_dec, xd, 1.0, 2.0, 1, 1, gap_l=0.60, trk_g=2)
    u_i1, xd = scc.place_inv(dec_c, cache, row_dec, xd, 1.0, 2.0, 1, 1, gap_l=0.80, trk_g=2)
    dec_p.setdefault("sw0",  []).append((*u_i0["a"], "metal1"))
    dec_p.setdefault("sw0b", []).append((*u_i0["y"], "metal1"))
    dec_p.setdefault("sw1",  []).append((*u_i1["a"], "metal1"))
    dec_p.setdefault("sw1b", []).append((*u_i1["y"], "metal1"))
    # 4x sst_and2_ctrl (NAND2 1.0/2.0 -> 0-via M1 -> INV 1.6/3.2) for s00, s01, s10, s11!
    y2_dec = row_dec.y_tracks[2]
    for a_n, b_n, s_n in (("sw1b", "sw0b", "s00"), ("sw1b", "sw0", "s01"), ("sw1", "sw0b", "s10"), ("sw1", "sw0", "s11")):
        un, xd = scc.place_nand2(dec_c, cache, row_dec, xd, 1.0, 2.0, 1, 1, gap_l=0.80, trk_a=1, trk_b=3)
        ui, xd = scc.place_inv(dec_c, cache, row_dec, xd, 1.6, 3.2, 1, 1, gap_l=0.68, trk_g=2)
        dec_c.wire("metal1", [(un["y_col_x"], y2_dec), ui["a"]], W_M1)
        dec_p.setdefault(a_n, []).append((*un["a"], "metal1"))
        dec_p.setdefault(b_n, []).append((*un["b"], "metal1"))
        dec_p.setdefault(s_n, []).append((*ui["y"], "metal1"))
    x_dec0 = 70.000
    x_dec_r = grid(max(x_dec0 + xd + 1.0, 124.0))
    scc.finish_cmos_row(dec_c, row_dec, -1.0, grid(x_dec_r - x_dec0), tap_pitch=2.0)
    mapped_dec = v5b._add_row_transformed(c, dec_c, dec_p, x_dec0, y_dec, False, False)
    for nm, pts in mapped_dec.items():
        all_nets.setdefault(nm, []).extend(pts)
    # Tie decoder VSS (y=4.0) to central VSS M3 spine & decoder VDD (y=13.5) to East VDD spine (x=124.0)!
    x_vdd_e = 124.000
    c.wire("metal1", [(x_vss_mid, y_dec), (x_dec0 - 1.0, y_dec)], 0.500)
    c.via1(x_vss_mid, y_dec); via2_clean(c, x_vss_mid, y_dec)
    y_dec_vdd = grid(y_dec + row_dec.height)  # 13.500
    c.wire("metal1", [(x_dec_r, y_dec_vdd), (x_vdd_e, y_dec_vdd)], 0.500)
    c.via1(x_vdd_e, y_dec_vdd); via2_clean(c, x_vdd_e, y_dec_vdd)

    # Place 4x LVT-NMOS Vref MUX switches (`Xsw00..11`: w=2.0 l=0.15 nf=1, guard=1) at y=22.0, x=[72..88.5]!
    p_sw = cache.device(N_LVT, dict(w=2.0, l=0.15, nf=1, m=1, conn_gates=1, guard=1))
    sw_xs = [72.0, 77.5, 83.0, 88.5]
    y_sw_row = 22.000
    u_sws = []
    for sx, vr_n, sel_n in zip(sw_xs, ("vr00", "vr01", "vr10", "vr11"), ("s00", "s01", "s10", "s11")):
        u_sw = sab._strap_mos_guard1(c, p_sw, "ndiffc", sx, y_sw_row, tie_sb=False)
        u_sws.append(u_sw)
        # Tie switch body to VSS M3 spine at x=65.0
        c.wire("metal2", [(x_vss_mid, u_sw["B"][1]), u_sw["B"]], 0.340)
        via2_clean(c, x_vss_mid, u_sw["B"][1])
        # Stagger S (-1.5 um) and G (+1.5 um) on M2 so vertical M4 trunks never collide!
        pt_s = (grid(u_sw["S"][0] - 1.500), u_sw["S"][1])
        pt_g = (grid(u_sw["G"][0] + 1.500), u_sw["G"][1])
        c.wire("metal2", [pt_s, u_sw["S"]], 0.300)
        c.wire("metal2", [u_sw["G"], pt_g], 0.300)
        add_pt(vr_n,  pt_s, "metal2")
        add_pt(sel_n, pt_g, "metal2")
    # Strap all 4 switch drains (`vref`) horizontally on M2 and feed 1 clean stub at x=88.5!
    c.wire("metal2", [u_sws[0]["D"], u_sws[-1]["D"]], 0.340)
    add_pt("vref", u_sws[-1]["D"], "metal2")

    # --- Zone 3: East-Lower-Mid (`x in [96..122], y in [16..38]`): 20x20 um Stacked MIM1+MIM2 Miller Cap (`Xcm1/2`) ---
    mim_cm = place_stacked_mim(
        c, cache, side=20.0, cols=1, rows=1,
        dx_c=109.000, dy_c=27.000,
        a_off=1.60, b3_off=1.60, b5_off=2.40,
        pillar_side="none",
    )
    # mim_cm: plate `a` (M4) -> `cm1`; outer plates `b3` (M3) + `b5` (M5) -> `vdrv`!
    # Bring mim_cm["a"] cleanly north out of mim_cm keepout box to (93.5, 43.0) on M3!
    ax_cm, ay_cm = mim_cm["a"]
    y_cm1_exit = 43.000
    c.wire("metal4", [(ax_cm, ay_cm), (ax_cm, y_cm1_exit)], 0.600)
    via3_pad(c, ax_cm, y_cm1_exit)
    c.wire("metal3", [(93.500, y_cm1_exit), (ax_cm, y_cm1_exit)], 0.500)
    add_pt("cm1", (93.500, y_cm1_exit), "metal3")
    # Connect mim_cm M3 (b3_pts) & M5 (b5_pts) to vdrv at East-North via M5 strap!
    y_vdrv_out = 78.000
    x_cm_b = grid(mim_cm["b5_pts"][0][0])
    c.wire("metal5", [(x_cm_b, mim_cm["b5_pts"][0][1]), (x_cm_b, y_vdrv_out)], 1.800)
    # Connect mim_cm["b3_pts"][0] on M3 East to x=121.5 -> North to y=41.0 -> via34 to M5 -> M5 West to x_cm_b!
    c.wire("metal3", [mim_cm["b3_pts"][0], (121.500, mim_cm["b3_pts"][0][1]), (121.500, 41.000)], 0.800)
    via3_array(c, 121.500, 41.000, nx=2, ny=2)
    via4_array(c, 121.500, 41.000, nx=1, ny=1)
    c.wire("metal5", [(x_cm_b, 41.000), (121.500, 41.000)], 1.600)

    # --- Zone 4: East-Upper-Mid (`y in [45..73]`, MIM-free!): Symmetrical PMOS-Input OTA ---
    # Row O1 (`y=47.0`): 4x NMOS mirrors Xn1, Xn2, Xn3, Xn4 (`N_STD w=4.0 l=0.50 nf=4`, total 16/0.50 each)
    p_n4 = cache.device(N_STD, dict(w=4.0, l=0.50, nf=4, m=1, conn_gates=1, guard=1))
    xs_o = [74.0, 86.0, 98.0, 110.0]
    y_o1 = 47.000
    u_n1 = sab._strap_mos_guard1(c, p_n4, "ndiffc", xs_o[0], y_o1, tie_sb=True)
    u_n2 = sab._strap_mos_guard1(c, p_n4, "ndiffc", xs_o[1], y_o1, tie_sb=True)
    u_n3 = sab._strap_mos_guard1(c, p_n4, "ndiffc", xs_o[2], y_o1, tie_sb=True)
    u_n4 = sab._strap_mos_guard1(c, p_n4, "ndiffc", xs_o[3], y_o1, tie_sb=True)
    def tap_mos(u: dict, term: str, dx: float) -> tuple[float, float]:
        px, py = u[term]
        pt = (grid(px + dx), py)
        if abs(dx) > 0.01:
            c.wire("metal2", [(px, py), pt], 0.340)
        return pt

    c.wire("metal2", [(x_vss_mid, u_n1["S"][1]), (u_n4["S_right"][0], u_n1["S"][1])], 0.560)
    via2_clean(c, x_vss_mid, u_n1["S"][1])
    # Diode-connected mirror gates on M2 directly! (Xn1.G==Xn2.G -> n1; Xn3.G==Xn4.G -> n2)
    c.wire("metal2", [u_n1["G"], u_n2["G"]], 0.340)
    c.wire("metal2", [u_n3["G"], u_n4["G"]], 0.340)
    add_pt("n1", tap_mos(u_n1, "D", +1.500), "metal2")
    add_pt("n1", tap_mos(u_n1, "G", -1.500), "metal2")
    add_pt("vg", tap_mos(u_n2, "D", +1.500), "metal2")
    add_pt("n2", tap_mos(u_n3, "D", +1.500), "metal2")
    add_pt("n2", tap_mos(u_n3, "G", -1.500), "metal2")
    add_pt("n3", tap_mos(u_n4, "D", +1.500), "metal2")

    # Row O2 (`y=57.0`): ABBA PMOS-LVT diff pair `Xinp` (2x 24/0.50 nf=6) & `Xinn` (2x 24/0.50 nf=6) = 48/0.50 each!
    p_dp = cache.device(P_LVT, dict(w=4.0, l=0.50, nf=6, m=1, conn_gates=1, guard=1))
    y_o2 = 57.000
    u_ip_l = sab._strap_mos_guard1(c, p_dp, "pdiffc", xs_o[0], y_o2, tie_sb=False)
    u_in_l = sab._strap_mos_guard1(c, p_dp, "pdiffc", xs_o[1], y_o2, tie_sb=False)
    u_in_r = sab._strap_mos_guard1(c, p_dp, "pdiffc", xs_o[2], y_o2, tie_sb=False)
    u_ip_r = sab._strap_mos_guard1(c, p_dp, "pdiffc", xs_o[3], y_o2, tie_sb=False)
    # Tie diff-pair bodies to VDD spine (x=124.0) & common `tail` source bus across all 4 segments!
    c.wire("metal2", [(u_ip_l["S"][0], u_ip_l["S"][1]), (u_ip_r["S_right"][0], u_ip_l["S"][1])], 0.440)
    add_pt("tail", (grid(u_ip_l["S"][0] + 4.000), u_ip_l["S"][1]), "metal2")
    c.wire("metal2", [(u_ip_l["B"][0], u_ip_l["B"][1]), (x_vdd_e, u_ip_l["B"][1])], 0.440)
    via2_clean(c, x_vdd_e, u_ip_l["B"][1])
    # Tie inner pair Xinn gates & drains directly on M2!
    c.wire("metal2", [u_in_l["G"], u_in_r["G"]], 0.340)
    c.wire("metal2", [u_in_l["D"], u_in_r["D"]], 0.340)
    for seg in (u_ip_l, u_ip_r):
        add_pt("vfb", tap_mos(seg, "G", -0.800), "metal2")
        add_pt("n1",  tap_mos(seg, "D", +1.800), "metal2")
    add_pt("vref", tap_mos(u_in_l, "G", 0.000), "metal2")
    add_pt("n2",   tap_mos(u_in_r, "D", +1.800), "metal2")

    # Row O3 (`y=67.5`): Xbp0 (16/0.5 nf=4), Xtail (32/0.5 nf=8), Xp3 (32/0.5 nf=8), Xp4 (32/0.5 nf=8)
    p_p4 = cache.device(P_STD, dict(w=4.0, l=0.50, nf=4, m=1, conn_gates=1, guard=1))
    p_p8 = cache.device(P_STD, dict(w=4.0, l=0.50, nf=8, m=1, conn_gates=1, guard=1))
    y_o3 = 67.500
    u_bp0  = sab._strap_mos_guard1(c, p_p4, "pdiffc", 72.5,  y_o3, tie_sb=True)
    u_tail = sab._strap_mos_guard1(c, p_p8, "pdiffc", 84.5,  y_o3, tie_sb=True)
    u_p3   = sab._strap_mos_guard1(c, p_p8, "pdiffc", 98.5,  y_o3, tie_sb=True)
    u_p4   = sab._strap_mos_guard1(c, p_p8, "pdiffc", 112.5, y_o3, tie_sb=True)
    c.wire("metal2", [(u_bp0["S"][0], u_bp0["S"][1]), (x_vdd_e, u_bp0["S"][1])], 0.560)
    via2_clean(c, x_vdd_e, u_bp0["S"][1])
    c.wire("metal2", [u_bp0["G"], u_tail["G"]], 0.340)
    c.wire("metal2", [u_p3["G"], u_p4["G"]], 0.340)
    add_pt("vbp",  tap_mos(u_bp0, "D", +1.500), "metal2")
    add_pt("vbp",  tap_mos(u_bp0, "G", -1.500), "metal2")
    add_pt("tail", tap_mos(u_tail, "D", +1.500), "metal2")
    add_pt("n3",   tap_mos(u_p3, "D", +1.500), "metal2")
    add_pt("n3",   tap_mos(u_p3, "G", -1.500), "metal2")
    add_pt("vg",   tap_mos(u_p4, "D", +1.500), "metal2")

    # --- Zone 5: East-North (`y=84.5`): Wide LVT-PMOS Pass Device `Xpass` (3x 10.0/0.35 nf=18 = 540/0.35!) ---
    p_pass = cache.device(P_LVT, dict(w=10.0, l=0.35, nf=18, m=1, conn_gates=1, guard=1))
    y_pass = 84.500
    pass_xs = [76.5, 94.5, 112.5]
    u_passes = [sab._strap_mos_guard1(c, p_pass, "pdiffc", px, y_pass, tie_sb=True) for px in pass_xs]
    # Strap all 3 Xpass gates horizontally on M2 and feed ONE point to router!
    c.wire("metal2", [u_passes[0]["G"], u_passes[-1]["G"]], 0.440)
    y_pass_s = u_passes[0]["S"][1]   # 83.300 -> VDD (S & B tied!)
    y_pass_d = u_passes[0]["D"][1]   # 85.700 -> VDRV!
    # VDD on M2+M3 at y_pass_s=83.3 (width 1.0 -> [82.8..83.8]), and M5 exit strictly East of x=114.0 at y=79.5!
    c.wire("metal2", [(u_passes[0]["S"][0], y_pass_s), (x_vdd_e, y_pass_s)], 1.000)
    c.wire("metal3", [(u_passes[0]["S"][0], y_pass_s), (x_vdd_e, y_pass_s)], 1.000)
    for px in pass_xs:
        for ox in (-4.0, 0.0, +4.0):
            via2_clean(c, grid(px + ox), y_pass_s)
    # East VDD spine (M3) from decoder (y=13.5) up to Xpass.S (y=83.3)
    c.wire("metal3", [(x_vdd_e, y_dec_vdd), (x_vdd_e, y_pass_s)], 1.400)
    y_vdd_m5 = 79.500
    via3_array(c, x_vdd_e, y_vdd_m5, nx=2, ny=2)
    via4_array(c, x_vdd_e, y_vdd_m5, nx=1, ny=1)
    via3_array(c, x_vdd_e, y_pass_s, nx=2, ny=1)
    c.wire("metal4", [(x_vdd_e, y_vdd_m5), (x_vdd_e, y_pass_s)], 1.400)
    c.rect("metal4", 116.000, grid(y_vdd_m5 - 0.800), x_east_edge, grid(y_vdd_m5 + 0.800))
    c.rect("metal5", 116.000, grid(y_vdd_m5 - 1.100), x_east_edge, grid(y_vdd_m5 + 1.100))

    # Heavy VDRV bus along y_pass_d=85.7 (`Xpass.D` -> `mim_cd["a"]` -> `r_rfb1/r_rbld` -> `mim_cm` M5 -> East exit!)
    # M3 starts at x=70.74 (Xpass.D), leaving x=69.000 100% OPEN on M3 for Xpass.G (`vg`) to descend cleanly!
    # M4 connects mim_cd["a"] (y=91.1) -> (66.2, 91.1) -> (66.2, 85.7) (>2.8 um clear of mim_cd VSS via3 at 62.525!)
    y_vdrv_m5 = 86.600
    c.wire("metal2", [(68.000, y_pass_d), (u_passes[-1]["D_right"][0], y_pass_d)], 1.000)
    c.wire("metal3", [(u_passes[0]["D"][0], y_pass_d), (121.000, y_pass_d)], 1.100)
    for px in pass_xs:
        for ox in (-4.0, 0.0, +4.0):
            via2_clean(c, grid(px + ox), y_pass_d)
    for px in (76.5, 94.5, 112.5):
        via3_array(c, px, y_pass_d, nx=3, ny=1)
    c.rect("metal4", 65.500, grid(y_pass_d - 0.600), x_east_edge, grid(y_vdrv_m5 + 0.800))
    # Connect mim_cd["a"] (45.865, 91.1) East to x=66.2 (3.0 um clear of mim_cd 62.625!), then down to y_pass_d on M4!
    c.wire("metal4", [(66.200, y_pass_d), (66.200, mim_cd["a"][1]), mim_cd["a"]], 1.400)
    # Connect vdrv_r (68.0, 87.5) down to (68.0, y_pass_d) on M2!
    c.wire("metal2", [(68.000, y_vdrv_r), (68.000, y_pass_d)], 0.500)
    all_nets.pop("vdrv_r", None)
    # Connect mim_cm M5 strap (x_cm_b=108.12, y=27.0..86.6) cleanly into VDRV M4/M5 at y_vdrv_m5=86.6!
    via4_array(c, x_cm_b, y_vdrv_m5, nx=1, ny=1)
    c.wire("metal5", [(x_cm_b, y_vdrv_out), (x_cm_b, y_vdrv_m5)], 1.800)
    c.rect("metal5", grid(x_cm_b - 1.000), grid(y_vdrv_m5 - 1.000), x_east_edge, grid(y_vdrv_m5 + 1.000))
    via4_array(c, 120.000, y_vdrv_m5, nx=1, ny=1)

    # Route Xpass.G (`vg`, y=89.98) West on M2 to x=69.0 -> via2 -> M3 straight South to y=76.5 (passes UNDER VDRV M4 & OVER vdrv_r M2!)
    y_xg = u_passes[0]["G"][1]
    c.wire("metal2", [(69.000, y_xg), u_passes[0]["G"]], 0.400)
    via2_clean(c, 69.000, y_xg)
    c.wire("metal3", [(69.000, 76.500), (69.000, y_xg)], 0.400)
    add_pt("vg", (69.000, 76.500), "metal3")

    # Export `sw0` & `sw1` to South perimeter (y = -0.400) cleanly on M4 strictly West of decoder (x >= 70.0)!
    y_sw_port = -0.400
    x_sw0, x_sw1 = 67.400, 69.000
    add_pt("sw0", (x_sw0, y_sw_port), "metal4")
    add_pt("sw1", (x_sw1, y_sw_port), "metal4")

    # --- Route ALL East-Bay active nets via ManhattanRouter (M3 horiz + M4 vert, strictly x >= 67!) ---
    raw_tracks = [grid(5.400 + 0.900 * k) for k in range(int((76.500 - 5.400) / 0.900) + 1)]
    m3_tracks = [yt for yt in raw_tracks if abs(yt - y_dec_vdd) >= 0.95 and abs(yt - y_dec) >= 1.15]
    router = ManhattanRouter(m3_tracks, m4_min_pitch=0.920)
    # Reserve mim_cm box (x in [95..123], y in [14.5..43.8]) on M3 and M4!
    for yt in m3_tracks:
        if 14.5 <= yt <= 43.8:
            router.reserve_m3_span(yt, 94.5, 123.0, "__mim_cm__")
        if yt <= y_vss_mid_top + 1.0:
            router.reserve_m3_pad(x_vss_mid, yt, "__vss_mid__")
        router.reserve_m3_pad(x_vdd_e, yt, "__vdd_e__")
    for xr in range(95, 124, 1):
        router.reserve_m4_seg(float(xr), 14.5, 43.8, "__mim_cm__")
    router.pre_register_nets(all_nets)
    pref_ldo = {"sw0": 5.400, "sw1": 6.300, "sw0b": 7.200, "sw1b": 8.100, "vr00": y_vr00, "vr01": y_vr01, "vr10": y_vr10, "vr11": y_vr11, "vfb": y_vfb_e, "vbp": y_vbp_e, "vg": y_vg_e, "cm1": y_cm1_e}
    for net_name, plist in sorted(all_nets.items(), key=lambda kv: (0 if kv[0] in ("sw0", "sw1") else 1, len(kv[1]))):
        router.route_net(c, net_name, plist, pref_y=pref_ldo.get(net_name))

    port_locs = {
        "vbg":  ("metal2", 0.000, y_vbg),
        "sw0":  ("metal4", x_sw0, y_sw_port),
        "sw1":  ("metal4", x_sw1, y_sw_port),
        "vdrv": ("metal5", x_east_edge, y_vdrv_m5),
        "vdd":  ("metal5", x_east_edge, y_vdd_m5),
        "vss":  ("metal5", 0.000, y_vss_m5),
    }
    if add_ports:
        for pnm in ("vbg", "sw0", "sw1", "vdrv", "vdd", "vss"):
            lyr, px, py = port_locs[pnm]
            c.port(pnm, lyr, px, py)

    return c, {
        "ports": port_locs,
        "vbg": (0.000, y_vbg),
        "vdrv": (x_east_edge, y_vdrv_m5),
        "vdd": (x_east_edge, y_vdd_m5),
        "vss": (x_east_edge, y_vss_m5),
        "sw0": (x_sw0, y_sw_port),
        "sw1": (x_sw1, y_sw_port),
        "x_east_edge": x_east_edge,
        "y_vss_m5": y_vss_m5,
    }


# ---------------------------------------------------------------------------
# 3. Upsized v6 4:1 MUX Pre-Driver Row + Static Enable-Gating Control Row
# ---------------------------------------------------------------------------

def _build_mux4_5g_v6_row(
    cache: PdkCache,
    is_main: bool,
    d_names: tuple[str, str, str, str],
    db_names: tuple[str, str, str, str],
    en_net: str | None,
    out_p_net: str | tuple[str, str],
    out_n_net: str | tuple[str, str],
    slot_order: tuple[int, int, int, int] = (3, 2, 1, 0),
) -> tuple[Cell, dict[str, list[tuple[float, float, str]]], float]:
    """Exact v6 Rev2 split-row 6-stage all-NAND2+INV 4:1 MUX + Pre-Driver (`sst_mux4_predrv[_en]_5g_v6`)."""
    row = scc.ROW_DRV
    c = Cell()
    nets: dict[str, list[tuple[float, float, str]]] = {}

    def add_pin(net: str, pt: tuple[float, float], lyr: str = "metal1") -> None:
        nets.setdefault(net, []).append((pt[0], pt[1], lyr))

    y0, y1, y2, y3, y4 = row.y_tracks
    y_e_trk, y_pre_trk, y_o_trk, y_en_trk = 4.460, 5.000, 5.540, 1.050
    gap = 0.600 if is_main else 0.580
    if is_main:
        s1 = (2.6, 6.0, 1, 2)
        s2 = (2.4, 6.0, 1, 2)
        s3 = (4.2, 16.0, 2, 6)
        s4 = (6.0, 16.0, 2, 6)
        s5 = (13.5, 54.0, 5, 18)
        s6_t = (18.0, 66.0, 6, 22)
        s6_b = (15.0, 54.0, 5, 18)
    else:
        s1 = (1.8, 4.2, 1, 2)
        s2 = (1.4, 2.8, 1, 1)
        s3 = (1.8, 5.4, 1, 2)
        s4 = (2.4, 4.4, 1, 2)
        s5 = (12.0, 14.0, 4, 5)
        s6 = (14.0, 42.0, 5, 14)

    x = 0.0
    en_xs: list[float] = []
    for in_names, onet in ((d_names, out_p_net), (db_names, out_n_net)):
        g_x: dict[int, float] = {}
        for k in slot_order:
            ug, x = scc.place_nand2(c, cache, row, x, *s1, gap_l=gap, trk_a=0, trk_b=4)
            add_pin(f"p{k}", ug["a"])
            add_pin(in_names[k], ug["b"])
            g_x[k] = ug["y_col_x"]
        uea, x = scc.place_nand2(c, cache, row, x, *s2, gap_l=gap, trk_a=0, trk_b=4)
        ueb, x = scc.place_nand2(c, cache, row, x, *s2, gap_l=gap, trk_a=0, trk_b=4)
        uoa, x = scc.place_nand2(c, cache, row, x, *s2, gap_l=gap, trk_a=0, trk_b=4)
        uob, x = scc.place_nand2(c, cache, row, x, *s2, gap_l=gap, trk_a=0, trk_b=4)
        for sx, dst_xs, y_dst, y_bus in (
            (g_x[0], (uea["a"][0], ueb["b"][0]), y4, 7.300),
            (g_x[1], (uoa["a"][0], uob["b"][0]), y4, 7.850),
            (g_x[2], (uea["b"][0], ueb["a"][0]), y0, 2.750),
            (g_x[3], (uoa["b"][0], uob["a"][0]), y0, 2.150),
        ):
            c.via1(sx, y2)
            c.wire("metal2", [(sx, y2), (sx, y_bus)], 0.240)
            for dx in dst_xs:
                c.via1(dx, y_dst)
                c.wire("metal2", [(dx, y_dst), (dx, y_bus)], 0.240)
            all_x = [sx, *dst_xs]
            c.wire("metal2", [(min(all_x), y_bus), (max(all_x), y_bus)], 0.240)
        ue_inv, x = scc.place_inv(c, cache, row, x, *s3, gap_l=gap, trk_g=1)
        uo_inv, x = scc.place_inv(c, cache, row, x, *s3, gap_l=gap, trk_g=3)
        e_xs = [uea["y_col_x"], ueb["y_col_x"], ue_inv["a"][0]]
        for px in e_xs:
            c.via1(px, y_e_trk)
        c.wire("metal2", [(min(e_xs), y_e_trk), (max(e_xs), y_e_trk)], 0.220)
        o_xs = [uoa["y_col_x"], uob["y_col_x"], uo_inv["a"][0]]
        for px in o_xs:
            c.via1(px, y_o_trk)
        c.wire("metal2", [(min(o_xs), y_o_trk), (max(o_xs), y_o_trk)], 0.220)
        um1a, x = scc.place_nand2(c, cache, row, x, *s4, gap_l=gap, trk_a=0, trk_b=4)
        um1b, x = scc.place_nand2(c, cache, row, x, *s4, gap_l=gap, trk_a=0, trk_b=4)
        for sx, y_src, dst_xs, y_dst, y_bus in (
            (ue_inv["y_col_x"], y4, (um1a["a"][0], um1b["b"][0]), y4, 7.300),
            (uo_inv["y_col_x"], y0, (um1a["b"][0], um1b["a"][0]), y0, 2.750),
        ):
            c.via1(sx, y_src)
            c.wire("metal2", [(sx, y_src), (sx, y_bus)], 0.240)
            for dx in dst_xs:
                c.via1(dx, y_dst)
                c.wire("metal2", [(dx, y_dst), (dx, y_bus)], 0.240)
            all_x = [sx, *dst_xs]
            c.wire("metal2", [(min(all_x), y_bus), (max(all_x), y_bus)], 0.240)
        if en_net is None:
            umb, x = scc.place_inv(c, cache, row, x, *s5, gap_l=gap, trk_g=2)
        else:
            umb, x = scc.place_nand2(c, cache, row, x, *s5, gap_l=gap, trk_a=2, trk_b=0)
            en_xs.append(umb["b"][0])
        p_xs = [um1a["y_col_x"], um1b["y_col_x"], umb["a"][0]]
        for px in p_xs:
            c.via1(px, y_pre_trk)
        c.wire("metal2", [(min(p_xs), y_pre_trk), (max(p_xs), y_pre_trk)], 0.220)
        if is_main:
            assert isinstance(onet, tuple)
            onet_t, onet_b = onet
            u2_t, x = scc.place_inv(c, cache, row, x, *s6_t, gap_l=gap, trk_g=2)
            u2_b, x = scc.place_inv(c, cache, row, x, *s6_b, gap_l=gap, trk_g=2)
            c.wire("metal1", [(umb["y_col_x"], y2), u2_t["a"]], W_M1)
            # Jump over u2_t on M2 at y=7.300 (clear of u2_t["y"] at y2=5.000!) -> u2_b["a"]!
            y_mid_br = 7.300
            c.via1(umb["y_col_x"], y2)
            c.via1(u2_b["a"][0], y2)
            c.wire("metal2", [(umb["y_col_x"], y2), (umb["y_col_x"], y_mid_br), (u2_b["a"][0], y_mid_br), (u2_b["a"][0], y2)], 0.280)
            add_pin(onet_t, u2_t["y"])
            add_pin(onet_b, u2_b["y"])
        else:
            assert isinstance(onet, str)
            u2, x = scc.place_inv(c, cache, row, x, *s6, gap_l=gap, trk_g=2)
            c.wire("metal1", [(umb["y_col_x"], y2), u2["a"]], W_M1)
            add_pin(onet, u2["y"])

    if en_net is not None:
        for px in en_xs:
            c.via1(px, y0)
            c.wire("metal2", [(px, y_en_trk), (px, y0)], 0.240)
        c.wire("metal2", [(min(en_xs), y_en_trk), (max(en_xs), y_en_trk)], 0.240)
        add_pin(en_net, (en_xs[-1], y_en_trk), "metal2")

    return c, nets, x


def _build_ctrl_row_v6(
    cache: PdkCache,
) -> tuple[Cell, dict[str, list[tuple[float, float, str]]], float]:
    """Build v6 static control-gating block (`Xei_inv` + 21x `sst_and2_ctrl`) on `ROW_DRV`."""
    row = scc.ROW_DRV
    c = Cell()
    nets: dict[str, list[tuple[float, float, str]]] = {}

    def add_pin(net: str, pt: tuple[float, float], lyr: str = "metal1") -> None:
        nets.setdefault(net, []).append((pt[0], pt[1], lyr))

    y2 = row.y_tracks[2]
    x = 0.0
    # Xei_inv: tx_ei -> act_en (1.2/2.4)
    uei, x = scc.place_inv(c, cache, row, x, 1.2, 2.4, 1, 1, gap_l=0.60, trk_g=2)
    add_pin("tx_ei", uei["a"])
    add_pin("act_en", uei["y"])

    # 21x sst_and2_ctrl (NAND2 1.0/2.0 -> 0-via M1 -> INV 1.6/3.2)
    and_specs = [
        ("act_en", "sw1",     "p_en"),
        ("act_en", "ffe_en",  "ffe_act"),
        ("m0",     "act_en",  "em0"),
        ("m1",     "act_en",  "em1"),
        ("m2",     "act_en",  "em2"),
        ("m3",     "act_en",  "em3"),
        ("m4",     "act_en",  "em4"),
        ("f0",     "ffe_act", "ef0"),
        ("f1",     "ffe_act", "ef1"),
        ("f2",     "ffe_act", "ef2"),
        ("m0",     "p_en",    "pm0"),
        ("m1",     "p_en",    "pm1"),
        ("m2",     "p_en",    "pm2"),
        ("m3",     "p_en",    "pm3"),
        ("m4",     "p_en",    "pm4"),
        ("f0",     "p_en",    "pf0"),
        ("f1",     "p_en",    "pf1"),
        ("f2",     "p_en",    "pf2"),
        ("pf0",    "ffe_act", "pfa0"),
        ("pf1",    "ffe_act", "pfa1"),
        ("pf2",    "ffe_act", "pfa2"),
    ]
    for a_n, b_n, y_n in and_specs:
        un, x = scc.place_nand2(c, cache, row, x, 1.0, 2.0, 1, 1, gap_l=0.80, trk_a=0, trk_b=4)
        ui, x = scc.place_inv(c, cache, row, x, 1.6, 3.2, 1, 1, gap_l=0.68, trk_g=2)
        c.wire("metal1", [(un["y_col_x"], y2), ui["a"]], W_M1)
        add_pin(a_n, un["a"])
        add_pin(b_n, un["b"])
        add_pin(y_n, ui["y"])

    return c, nets, x


# ---------------------------------------------------------------------------
# 4. Complete 5.0 Gb/s Full-Swing Variable-Swing Driver (`serdes_tx_sst_driver_v6_pdk`)
# ---------------------------------------------------------------------------

def build_sst_driver_v6(cache: PdkCache, add_ports: bool = True) -> tuple[Cell, dict]:
    """Assemble `serdes_tx_sst_driver_v6_pdk` (30 TG slices + 4-level LDO + 3 CMOS rows, 30 ports)."""
    c = Cell()
    row = scc.ROW_DRV

    # 1. West Block: 4-level Constant-Beta PMOS-Pass LDO (`x in [0..126.0], y in [0..93.5]`)
    ldo_cell, ldo_meta = build_sst_vdrv_ldo_v6(cache, add_ports=False)
    c.include(ldo_cell, dx=0.0, dy=0.0)

    # 2. East-South Block: 3 Dedicated High-Speed CMOS Rows (`ROW_DRV`, H=10.20 um)
    #    * Row 0 (y=3.0..13.2):  Xpg_5g (West) + ctrl_row_v6 (East -> zero extra height!)
    #    * Row 1 (y=29.0..39.2): Xmux_f_v6 (East-aligned; +15.8 um Ch0-1 for ctrl + double-spaced p0..p3!)
    #    * Row 2 (y=50.0..60.2): Xmux_m_v6 (West-aligned mirrored -> mp/mn exit straight West!)
    x_cmos0 = 136.400
    x_cmos_l = grid(x_cmos0 - 0.800)  # 135.600
    y_r0_vss, y_r0_vdd = 3.000,  grid(3.000  + row.height)  # 3.00..13.20
    y_r1_vss, y_r1_vdd = 29.000, grid(29.000 + row.height)  # 29.00..39.20
    y_r2_vss, y_r2_vdd = 50.000, grid(50.000 + row.height)  # 50.00..60.20

    pg_cell, pg_nets, pg_w = v5b._build_pulsegen_5g_row(cache)
    ct_cell, ct_nets, ct_w = _build_ctrl_row_v6(cache)
    mf_cell, mf_nets, mf_w = _build_mux4_5g_v6_row(
        cache, is_main=False,
        d_names=("db3", "db0", "db1", "db2"), db_names=("d3", "d0", "d1", "d2"),
        en_net="ffe_act", out_p_net="fp", out_n_net="fn", slot_order=(3, 2, 1, 0),
    )
    mm_cell, mm_nets, mm_w = _build_mux4_5g_v6_row(
        cache, is_main=True,
        d_names=("d0", "d1", "d2", "d3"), db_names=("db0", "db1", "db2", "db3"),
        en_net=None, out_p_net=("mp_t", "mp_b"), out_n_net=("mn_t", "mn_b"), slot_order=(3, 2, 1, 0),
    )

    x_arr_l = 138.000
    slice_cell, smeta = build_sst_slice_unit_v6(cache, add_ports=False)
    pitch = smeta["pitch_x"]     # 15.600
    hx = smeta["half_x"]         # 7.800
    gap_mf = 0.800

    def col_cx(col_idx: int, split_after: int) -> float:
        extra = gap_mf if col_idx > split_after else 0.0
        return grid(x_arr_l + hx + col_idx * pitch + extra)

    # Top (15): m3(0:8), m2(8:12), m0(12:13) | gap | f1(13:15)
    # Bot (15): m4(0:8), m1(8:10) | gap | f2(10:14), f0(14:15)
    top_cxs = [col_cx(i, 12) for i in range(15)]
    bot_cxs = [col_cx(i, 9)  for i in range(15)]
    x_arr_r = grid(top_cxs[-1] + hx)  # 372.800

    x_ct_off = grid(pg_w + 6.000)
    x_mf_l = grid(max(x_cmos0 + 1.000, x_arr_r - 1.500 - mf_w))
    x_mm_r = grid(x_cmos0 + mm_w + 2.700)
    x_cmos_r = grid(max(x_cmos0 + x_ct_off + ct_w + 2.000, x_mf_l + mf_w + 1.500, x_mm_r + 1.500, x_arr_r))

    all_nets: dict[str, list[tuple[float, float, str]]] = {}

    def merge_pins(pmap: dict[str, list[tuple[float, float, str]]]) -> None:
        for net, pts in pmap.items():
            all_nets.setdefault(net, []).extend(pts)

    # Row 0: Xpg_5g (West) + ctrl_row_v6 (East)
    r0_cell = Cell()
    r0_pins: dict[str, list[tuple[float, float, str]]] = {}
    for net, pts in v5b._add_row_transformed(r0_cell, pg_cell, pg_nets, 0.0, 0.0, False, False).items():
        r0_pins.setdefault(net, []).extend(pts)
    for net, pts in v5b._add_row_transformed(r0_cell, ct_cell, ct_nets, x_ct_off, 0.0, False, False).items():
        r0_pins.setdefault(net, []).extend(pts)
    scc.finish_cmos_row(r0_cell, row, grid(x_cmos_l - x_cmos0), grid(x_cmos_r - x_cmos0), tap_pitch=1.6)
    merge_pins(v5b._add_row_transformed(c, r0_cell, r0_pins, x_cmos0, y_r0_vss, False, False))

    # Row 1: Xmux_f_v6 (East-aligned)
    r1_cell = Cell()
    r1_mf_pins = v5b._add_row_transformed(r1_cell, mf_cell, mf_nets, grid(x_mf_l - x_cmos0), 0.0, False, False)
    scc.finish_cmos_row(r1_cell, row, grid(x_cmos_l - x_cmos0), grid(x_cmos_r - x_cmos0), tap_pitch=1.6)
    merge_pins(v5b._add_row_transformed(c, r1_cell, r1_mf_pins, x_cmos0, y_r1_vss, False, False))

    # Row 2: Xmux_m_v6 (West-aligned mirrored -> mp/mn directly at x~137!)
    r2_cell = Cell()
    r2_mm_pins = v5b._add_row_transformed(r2_cell, mm_cell, mm_nets, grid(x_mm_r - x_cmos0), 0.0, False, True)
    scc.finish_cmos_row(r2_cell, row, grid(x_cmos_l - x_cmos0), grid(x_cmos_r - x_cmos0), tap_pitch=1.6)
    merge_pins(v5b._add_row_transformed(c, r2_cell, r2_mm_pins, x_cmos0, y_r2_vss, False, False))

    # Low-R M2 over-straps directly atop ALL 6 CMOS M1 power rails
    x_pwr_l = 135.000
    for y_rail, is_vss in (
        (y_r0_vss, True), (y_r0_vdd, False),
        (y_r1_vss, True), (y_r1_vdd, False),
        (y_r2_vss, True), (y_r2_vdd, False),
    ):
        x_l_start = x_pwr_l if is_vss else x_cmos_l
        c.wire("metal1", [(x_l_start, y_rail), (x_cmos_r, y_rail)], 0.540)
        c.wire("metal2", [(x_l_start, y_rail), (x_cmos_r, y_rail)], 0.960)
        v1_pitch = 2.0 if is_vss else 2.8
        n_v1 = max(2, int((x_cmos_r - x_cmos_l) // v1_pitch) + 1)
        for i in range(n_v1 + 1):
            vx = grid(x_cmos_l + 0.400 + (x_cmos_r - x_cmos_l - 0.800) * i / n_v1)
            c.via1(vx, y_rail)
    for y_vss_r in (y_r0_vss, y_r1_vss, y_r2_vss):
        c.via1(x_pwr_l, y_vss_r)
        via2_clean(c, x_pwr_l, y_vss_r)
    c.wire("metal3", [(x_pwr_l, y_r0_vss), (x_pwr_l, y_r2_vss)], 1.000)

    # 3. East-North Block: 30-Slice Face-to-Face Mirrored Array (`2 x 15` TG v6 slices!)
    y_seam = 128.000
    y_row_t = grid(y_seam + 6.400)   # 134.400
    y_row_b = grid(y_seam - 6.400)   # 121.600 -> bot y_en_port = 72.490 (>12 um above Row 2 VDD 60.20!)

    for cx in top_cxs:
        c.include(slice_cell, dx=cx, dy=y_row_t, mirror_y=False)
    for cx in bot_cxs:
        c.include(slice_cell, dx=cx, dy=y_row_b, mirror_y=True)

    # Bridge across the 0.80 um Main/FFE split gap (pad_p, pad_n, vdrv, vss, vdd, nwell, pwell — NOT din_p/din_n!)
    c.rect("pwell", x_arr_l, grid(y_row_b - 46.500), x_arr_r, grid(y_row_t + 46.500))
    for y_orig, mir, split_cxs in (
        (y_row_t, False, (top_cxs[12], top_cxs[13])),
        (y_row_b, True,  (bot_cxs[9],  bot_cxs[10])),
    ):
        xb1, xb2 = grid(split_cxs[0] + hx - 0.10), grid(split_cxs[1] - hx + 0.10)
        def ym(yl: float) -> float:
            return grid(y_orig + (-yl if mir else yl))
        c.rect("metal4", xb1, grid(ym(smeta["y_pad_p"]) - 0.40), xb2, grid(ym(smeta["y_pad_p"]) + 0.40))
        c.rect("metal4", xb1, grid(ym(smeta["y_pad_n"]) - 0.40), xb2, grid(ym(smeta["y_pad_n"]) + 0.40))
        c.rect("metal4", xb1, grid(ym(smeta["y_vdrv"]) - 0.70),  xb2, grid(ym(smeta["y_vdrv"]) + 0.70))
        c.rect("metal1", xb1, grid(ym(smeta["y_vdrv"]) - 0.30),  xb2, grid(ym(smeta["y_vdrv"]) + 0.30))
        c.rect("metal3", xb1, grid(ym(smeta["y_vss_pwr"]) - 0.55), xb2, grid(ym(smeta["y_vss_pwr"]) + 0.55))
        c.rect("metal1", xb1, grid(ym(smeta["y_vss_pwr"]) - 0.30), xb2, grid(ym(smeta["y_vss_pwr"]) + 0.30))
        for yv in smeta["vss_b2_ys"]:
            c.rect("metal3", xb1, grid(ym(yv) - 0.30), xb2, grid(ym(yv) + 0.30))
            c.rect("metal1", xb1, grid(ym(yv) - 0.24), xb2, grid(ym(yv) + 0.24))
        for yv in smeta["vdd_b2_ys"]:
            c.rect("metal3", xb1, grid(ym(yv) - 0.36), xb2, grid(ym(yv) + 0.36))
            c.rect("metal1", xb1, grid(ym(yv) - 0.24), xb2, grid(ym(yv) + 0.24))
        nw1, nw2 = sorted((ym(smeta["y_vdrv_nw1"]), ym(smeta["y_vdrv_nw2"])))
        c.rect("nwell", xb1, nw1, xb2, nw2)
        for y_nw_a, y_nw_b in ((smeta["y_b2_0"] + 5.0, smeta["y_b2_0"] + 13.4), (smeta["y_b2_1"] + 5.0, smeta["y_b2_top"] + 0.70)):
            nwa, nwb = sorted((ym(y_nw_a), ym(y_nw_b)))
            c.rect("nwell", xb1, nwa, xb2, nwb)

    # 4. East Corridor (`x >= x_arr_r`): Pad_p/Pad_n Trunks, FFE Din, Top-Enable Trunks, VDD/VSS M5 Spines!
    y_padp_t = grid(y_row_t + smeta["y_pad_p"])   # 120.075
    y_padn_t = grid(y_row_t + smeta["y_pad_n"])   # 117.715
    y_padn_b = grid(y_row_b - smeta["y_pad_n"])   # 116.285
    y_padp_b = grid(y_row_b - smeta["y_pad_p"])   # 113.925

    x_e_base = grid(max(x_arr_r, x_cmos_r))
    x_padn_j = grid(x_e_base + 1.200)
    x_vdd_e  = grid(x_e_base + 2.800)
    x_padp_j = grid(x_e_base + 5.400)
    x_fn_v   = grid(x_e_base + 7.400)
    x_fp_v   = grid(x_e_base + 8.600)
    # 8 static Top-row enable M3 vertical trunks at 1.05 um pitch (> m4_min_pitch=0.96, pass cleanly UNDER pad_p/pad_n M4!)
    top_en_names = ["em3", "pm3", "em2", "pm2", "em0", "pm0", "ef1", "pfa1"]
    top_en_xs = {nm: grid(x_fp_v + 1.500 + 1.050 * idx) for idx, nm in enumerate(top_en_names)}
    x_vss_m5_e = grid(top_en_xs["pfa1"] + 3.000)
    x_vdd_m5_e = grid(x_vss_m5_e + 4.400)
    x_pad_out  = grid(x_vdd_m5_e + 2.600)

    # Pad_n (M4 U-bridge -> East out at y_seam)
    c.wire("metal4", [(x_arr_r, y_padn_t), (x_padn_j, y_padn_t), (x_padn_j, y_padn_b), (x_arr_r, y_padn_b)], 0.800)
    c.wire("metal4", [(x_padn_j, y_seam), (x_pad_out, y_seam)], 1.000)

    # Pad_p (M4 -> M5 vertical hop over pad_n -> M4 East out at y_padp_t)
    c.wire("metal4", [(x_arr_r, y_padp_t), (x_padp_j, y_padp_t)], 0.800)
    c.wire("metal4", [(x_arr_r, y_padp_b), (x_padp_j, y_padp_b)], 0.800)
    via4_array(c, x_padp_j, y_padp_t, nx=1, ny=1)
    via4_array(c, x_padp_j, y_padp_b, nx=1, ny=1)
    c.wire("metal5", [(x_padp_j, y_padp_b), (x_padp_j, y_padp_t)], 1.800)
    c.wire("metal4", [(x_padp_j, y_padp_t), (x_pad_out, y_padp_t)], 1.000)

    # ZERO-CROSSING M5 POWER PLAN (minimum >= 2.2 um between ALL unrelated M5 nets!):
    #   * VDRV M5: West spine x=127.6 (y=86.6..146.0) -> crosses VDD M5 spine (x=131.6) strictly on M4!
    #              Then M5 slice straps start at x=135.2 (2.5 um East of VDD M5 spine!) -> x_arr_r!
    #   * VDD  M5: West spine x=131.6 (y=13.2..180.5) fed by LDO.vdd at y=79.5 (7.1 um below VDRV 86.6!)
    #              -> horizontal M5 straps stop at x=373.0 (20 um West of VSS East spine 393.4!)
    #              -> top strap y_vdd_t1 (180.5, 9.2 um ABOVE VSS East spine top 171.3!) reaches East VDD spine x_vdd_m5_e!
    #   * VSS  M5: Bottom bus y=1.5 (0..x_vss_m5_e) + East spine x_vss_m5_e (1.5..171.3)
    #              -> horizontal M5 straps stop at x=135.2 (2.5 um East of VDD West spine 131.6!)
    y_vdrv_t = grid(y_row_t + smeta["y_vdrv"])    # 145.960
    y_vdrv_b = grid(y_row_b - smeta["y_vdrv"])    # 110.040
    y_vdrv_ldo = ldo_meta["vdrv"][1]              # 86.600
    x_vdrv_sp = 127.600
    x_vdd_sp  = 131.600
    x_m5_arr_l = 135.400  # strictly >= 2.7 um East of x_vdd_sp M5 right edge (132.7)!

    c.wire("metal4", [(ldo_meta["vdrv"][0], y_vdrv_ldo), (x_vdrv_sp, y_vdrv_ldo), (x_vdrv_sp, y_vdrv_t)], 2.000)
    c.wire("metal4", [(x_vdrv_sp, y_vdrv_b), (x_arr_l, y_vdrv_b)], 1.600)
    c.wire("metal4", [(x_vdrv_sp, y_vdrv_t), (x_arr_l, y_vdrv_t)], 1.600)
    for yv in (y_vdrv_ldo, y_vdrv_b, y_vdrv_t):
        via4_array(c, x_vdrv_sp, yv, nx=1, ny=1)
    c.wire("metal5", [(ldo_meta["vdrv"][0], y_vdrv_ldo), (x_vdrv_sp, y_vdrv_ldo), (x_vdrv_sp, y_vdrv_t)], 2.200)
    for y_vs, row_cxs in ((y_vdrv_t, top_cxs), (y_vdrv_b, bot_cxs)):
        # y_vdrv is 100% clear on M4 across every slice -> place via4_array directly at cx!
        c.wire("metal5", [(row_cxs[0], y_vs), (row_cxs[-1], y_vs)], 2.200)
        for sidx in (0, 3, 7, 11, 14):
            via4_array(c, row_cxs[sidx], y_vs, nx=1, ny=1)

    # Heavy VDD distribution (LDO.vdd at (126.0, 79.5) -> West M5 spine x=131.6 + top bridge to East M5 spine x_vdd_m5_e)
    y_vdd_t0 = grid(y_row_t + smeta["vdd_b2_ys"][0])  # 162.110
    y_vdd_t1 = grid(y_row_t + smeta["vdd_b2_ys"][1])  # 180.510
    y_vdd_b0 = grid(y_row_b - smeta["vdd_b2_ys"][0])  # 93.890
    y_vdd_b1 = grid(y_row_b - smeta["vdd_b2_ys"][1])  # 75.490
    y_vdd_ldo = ldo_meta["vdd"][1]                    # 79.500
    c.wire("metal5", [(ldo_meta["vdd"][0], y_vdd_ldo), (x_vdd_sp, y_vdd_ldo)], 2.200)
    c.wire("metal5", [(x_vdd_sp, y_r0_vdd), (x_vdd_sp, y_vdd_t1)], 2.200)
    # Stitch all 4 slice VDD M3 rails cleanly OUTSIDE the slice Band-2 active M4 zone (West at x_vdd_sp=131.6 & East at x_vdd_e=375.6)!
    # M3 bridges from x_vdd_sp (131.6) -> x_arr_l (138.0) pass cleanly UNDER mp/mn M4 trunks -> ZERO Band-2 M4 interference!
    for y_vr, x_m5_r in (
        (y_vdd_t1, x_vdd_m5_e),  # Top-most rail bridges cleanly ABOVE VSS East spine (171.3) to x_vdd_m5_e!
        (y_vdd_t0, x_vdd_e),
        (y_vdd_b1, x_vdd_e),
        (y_vdd_b0, x_vdd_e),
    ):
        c.wire("metal5", [(x_vdd_sp, y_vr), (x_m5_r, y_vr)], 2.200)
        c.wire("metal3", [(x_vdd_sp, y_vr), (x_arr_l, y_vr)], 0.720)
        via3_array(c, x_vdd_sp, y_vr, nx=2, ny=1)
        via4_array(c, x_vdd_sp, y_vr, nx=1, ny=1)
    # East VDD M5 spine from y=-0.500 up to y_vdd_t1 + East M3 tie for slice & CMOS VDD rails
    c.wire("metal5", [(x_vdd_m5_e, -0.500), (x_vdd_m5_e, y_vdd_t1)], 2.400)
    c.wire("metal3", [(x_vdd_e, y_vdd_b1), (x_vdd_e, y_vdd_t1)], 1.200)
    for y_vr in (y_vdd_b1, y_vdd_b0, y_vdd_t0, y_vdd_t1):
        c.wire("metal3", [(x_arr_r, y_vr), (x_vdd_e, y_vr)], 0.720)
        # Only drop M4/M5 via4 at inner rails (y_vdd_b0, y_vdd_t0) so x_vdd_e M4 stays 19 um clear of fp/fn at y_dinp_b/t!
        if y_vr in (y_vdd_b0, y_vdd_t0):
            via3_array(c, x_vdd_e, y_vr, nx=2, ny=1)
            via4_array(c, x_vdd_e, y_vr, nx=1, ny=1)
    c.wire("metal2", [(x_vdd_e, y_r0_vdd), (x_vdd_e, y_vdd_b1)], 1.400)
    for vx_off in (-0.300, +0.300):
        via2_clean(c, grid(x_vdd_e + vx_off), y_vdd_b1)
    for y_rv in (y_r0_vdd, y_r1_vdd, y_r2_vdd):
        c.wire("metal2", [(x_cmos_r, y_rv), (x_vdd_e, y_rv)], 1.000)
        # CMOS VDD M5 straps stop at x_arr_r (20 um West of x_vss_m5_e -> ZERO M5 crossing!)
        c.wire("metal5", [(x_vdd_sp, y_rv), (x_arr_r, y_rv)], 2.000)
        via4_array(c, x_vdd_sp, y_rv, nx=1, ny=1)
        via3_array(c, x_vdd_sp, y_rv, nx=2, ny=1)
        via2_clean(c, x_vdd_sp, y_rv)
        c.wire("metal2", [(x_vdd_sp, y_rv), (x_cmos_l, y_rv)], 0.900)
        for xs in (154.0, 223.0, 288.0, 355.0):
            via4_array(c, xs, y_rv, nx=1, ny=1)
            via3_array(c, xs, y_rv, nx=2, ny=1)
            for dxv in (-0.300, +0.300):
                via2_clean(c, grid(xs + dxv), y_rv)

    # Heavy VSS distribution (Bottom M5 bus y=1.5 from LDO x=0..x_vss_m5_e + East M5 spine x_vss_m5_e + slice M5 straps!)
    y_vss_pt  = grid(y_row_t + smeta["y_vss_pwr"])     # 140.810
    y_vss_pb  = grid(y_row_b - smeta["y_vss_pwr"])     # 115.190
    y_vss_t0  = grid(y_row_t + smeta["vss_b2_ys"][0])  # 152.910
    y_vss_t1  = grid(y_row_t + smeta["vss_b2_ys"][1])  # 171.310
    y_vss_b0  = grid(y_row_b - smeta["vss_b2_ys"][0])  # 103.090
    y_vss_b1  = grid(y_row_b - smeta["vss_b2_ys"][1])  # 84.690
    y_vss_m5_bot = ldo_meta["y_vss_m5"]                # 1.500

    # Bottom M5 VSS bus from LDO x=125.0 all the way East to x_vss_m5_e (10.6 um below x_vdd_sp bottom y_r0_vdd=13.2!)
    c.rect("metal5", grid(ldo_meta["x_east_edge"] - 1.000), grid(y_vss_m5_bot - 1.100), grid(x_vss_m5_e + 1.400), grid(y_vss_m5_bot + 1.100))
    # East M5 VSS spine from y_vss_m5_bot up to y_vss_pt (140.81) — 2.2 um West of x_vdd_m5_e & 39 um below y_vdd_t1!
    c.wire("metal5", [(x_vss_m5_e, y_vss_m5_bot), (x_vss_m5_e, y_vss_pt)], 2.400)
    # Connect West CMOS M3 VSS spine (x_pwr_l=135.0) down to bottom M5 VSS at (135.0, y_vss_m5_bot)
    c.wire("metal3", [(x_pwr_l, y_vss_m5_bot), (x_pwr_l, y_r2_vss)], 1.200)
    via3_array(c, x_pwr_l, y_vss_m5_bot, nx=2, ny=1)
    via4_array(c, x_pwr_l, y_vss_m5_bot, nx=1, ny=1)
    # Horizontal M5 straps over CMOS VSS rails start at x_m5_arr_l=135.4 (>2.7 um East of x_vdd_sp=131.6!)
    cmos_vss_pillars = (154.0, 223.0, 288.0, 355.0)
    cmos_vdd_pillars = (154.0, 223.0, 288.0, 355.0)
    for y_rv in (y_r0_vss, y_r1_vss, y_r2_vss):
        if y_rv != y_r0_vss:
            c.wire("metal5", [(x_m5_arr_l, y_rv), (x_vss_m5_e, y_rv)], 2.000)
        for xs in cmos_vss_pillars:
            if y_rv == y_r0_vss:
                c.wire("metal3", [(xs, y_vss_m5_bot), (xs, y_r0_vss)], 0.900)
                via2_clean(c, xs, y_r0_vss)
                via3_array(c, xs, y_vss_m5_bot, nx=2, ny=1)
                via4_array(c, xs, y_vss_m5_bot, nx=1, ny=1)
            else:
                via4_array(c, xs, y_rv, nx=1, ny=1)
                via3_array(c, xs, y_rv, nx=2, ny=1)
                for dxv in (-0.300, +0.300):
                    via2_clean(c, grid(xs + dxv), y_rv)
    # Heavy M5 VSS straps along the 100%-M4-empty Band-1A power rails (`y_vss_pb`, `y_vss_pt`)!
    # Every slice already ties its Band-2 `vss_b2_ys` directly to `y_vss_pwr` on M2 every 15.6 um!
    for y_vs, row_cxs in ((y_vss_pb, bot_cxs), (y_vss_pt, top_cxs)):
        c.wire("metal5", [(row_cxs[0], y_vs), (x_vss_m5_e, y_vs)], 2.200)
        for sidx in (0, 3, 7, 11, 14):
            cx = row_cxs[sidx]
            via3_array(c, cx, y_vs, nx=2, ny=1)
            via4_array(c, cx, y_vs, nx=1, ny=1)

    # 5. Connect Slice Bank Enables (`en` & `en_p`) for Bottom & Top Rows + `mp/mn/fp/fn` Data Buses!
    # Bottom Row (4 banks x 2 enables = 8 buses right below array at y_en_b=60.3 & y_enp_b=59.3!)
    y_en_b_pin = grid(y_row_b - smeta["y_en_port"])  # 61.490
    y_en_b_bus = grid(y_en_b_pin - 1.200)            # 60.290
    y_enp_b_bus = grid(y_en_b_pin - 2.200)           # 59.290
    bot_banks = [
        ("em4", "pm4",  bot_cxs[0:8]),
        ("em1", "pm1",  bot_cxs[8:10]),
        ("ef2", "pfa2", bot_cxs[10:14]),
        ("ef0", "pfa0", bot_cxs[14:15]),
    ]
    bot_en_reserve: list[tuple[float, float, float, str]] = []
    for en_n, enp_n, cxs in bot_banks:
        # `en` pins at (cx + x_en_pin, y_en_b_pin) on M4 -> drop M4 to y_en_b_bus -> via3 -> M3 horizontal strap!
        en_xs = [grid(cx + smeta["x_en_pin"]) for cx in cxs]
        for ex in en_xs:
            c.wire("metal4", [(ex, y_en_b_bus), (ex, y_en_b_pin)], 0.440)
            via3_pad(c, ex, y_en_b_bus)
            bot_en_reserve.append((ex, y_en_b_bus - 0.600, y_en_b_pin, "__bot_en_pin__"))
        if len(en_xs) > 1:
            c.wire("metal3", [(en_xs[0], y_en_b_bus), (en_xs[-1], y_en_b_bus)], 0.400)
        # Offset router tap by -2.40 um along M3 so router via3 NEVER crowds slice pin via3_pad!
        en_tap_x = grid(en_xs[-1] - 2.400)
        c.wire("metal3", [(en_tap_x, y_en_b_bus), (en_xs[-1], y_en_b_bus)], 0.400)
        all_nets.setdefault(en_n, []).append((en_tap_x, y_en_b_bus, "metal3"))

        # `en_p` pins at (cx + x_enp_pin, y_en_b_pin) on M4 -> drop M4 to y_enp_b_bus -> via3 -> M3 horizontal strap!
        enp_xs = [grid(cx + smeta["x_enp_pin"]) for cx in cxs]
        for ex in enp_xs:
            c.wire("metal4", [(ex, y_enp_b_bus), (ex, y_en_b_pin)], 0.440)
            via3_pad(c, ex, y_enp_b_bus)
            bot_en_reserve.append((ex, y_enp_b_bus - 0.600, y_en_b_pin, "__bot_en_pin__"))
        if len(enp_xs) > 1:
            c.wire("metal3", [(enp_xs[0], y_enp_b_bus), (enp_xs[-1], y_enp_b_bus)], 0.400)
        enp_tap_x = grid(enp_xs[-1] - 2.400)
        c.wire("metal3", [(enp_tap_x, y_enp_b_bus), (enp_xs[-1], y_enp_b_bus)], 0.400)
        all_nets.setdefault(enp_n, []).append((enp_tap_x, y_enp_b_bus, "metal3"))

    # Top Row (4 banks x 2 enables = 8 buses right above array at y_en_t_bus=173.7 & y_enp_t_bus=174.7,
    # fed via 8 dedicated East M3 trunks at top_en_xs -> M4 horizontal turns above 175.6!)
    y_en_t_pin = grid(y_row_t + smeta["y_en_port"])  # 172.510
    y_en_t_bus = grid(y_en_t_pin + 1.200)            # 173.710
    y_enp_t_bus = grid(y_en_t_pin + 2.200)           # 174.710
    top_banks = [
        ("em3", "pm3",  top_cxs[0:8]),
        ("em2", "pm2",  top_cxs[8:12]),
        ("em0", "pm0",  top_cxs[12:13]),
        ("ef1", "pfa1", top_cxs[13:15]),
    ]
    top_bank_taps: dict[str, tuple[float, float]] = {}
    for en_n, enp_n, cxs in top_banks:
        en_xs = [grid(cx + smeta["x_en_pin"]) for cx in cxs]
        for ex in en_xs:
            c.wire("metal4", [(ex, y_en_t_pin), (ex, y_en_t_bus)], 0.440)
            via3_pad(c, ex, y_en_t_bus)
        if len(en_xs) > 1:
            c.wire("metal3", [(en_xs[0], y_en_t_bus), (en_xs[-1], y_en_t_bus)], 0.400)
        top_bank_taps[en_n] = (en_xs[-1], y_en_t_bus)

        enp_xs = [grid(cx + smeta["x_enp_pin"]) for cx in cxs]
        for ex in enp_xs:
            c.wire("metal4", [(ex, y_en_t_pin), (ex, y_enp_t_bus)], 0.440)
            via3_pad(c, ex, y_enp_t_bus)
        if len(enp_xs) > 1:
            c.wire("metal3", [(enp_xs[0], y_enp_t_bus), (enp_xs[-1], y_enp_t_bus)], 0.400)
        top_bank_taps[enp_n] = (enp_xs[-1], y_enp_t_bus)

    # Connect each of the 8 Top-row bank taps East on M3 (at y_turn) -> M3 South to y=68.9 -> router!
    y_top_en_hop = 68.900
    top_en_taps_y = [67.100, 66.200, 65.300, 64.400, 63.500, 62.600, 56.300, 55.400]
    for idx, nm in enumerate(top_en_names):
        xt = top_en_xs[nm]
        bx, by = top_bank_taps[nm]
        y_turn = grid(y_enp_t_bus + 1.400 + 0.960 * idx)
        c.wire("metal3", [(xt, y_top_en_hop), (xt, y_turn), (bx, y_turn)], 0.400)
        via3_pad(c, bx, y_turn)
        c.wire("metal4", [(bx, by), (bx, y_turn)], 0.440)
        # At bottom (y_top_en_hop = 68.9), hop via3 to M4 -> down to exact router track y_tap!
        y_tap = top_en_taps_y[idx]
        via3_pad(c, xt, y_top_en_hop)
        c.wire("metal4", [(xt, y_tap), (xt, y_top_en_hop)], 0.440)
        all_nets.setdefault(nm, []).append((xt, y_tap, "metal4"))

    y_north_edge = grid(y_enp_t_bus + 1.400 + 0.960 * len(top_en_names) + 1.000)

    # Connect Split-Row Main (`mp_t/mn_t` Top 13 slices, `mp_b/mn_b` Bot 10 slices) & FFE (`fp/fn`) Trunks!
    y_dinp_b = grid(y_row_b - smeta["y_din_p"])  # 74.490
    y_dinn_b = grid(y_row_b - smeta["y_din_n"])  # 73.090
    y_dinp_t = grid(y_row_t + smeta["y_din_p"])  # 181.510
    y_dinn_t = grid(y_row_t + smeta["y_din_n"])  # 182.910

    x_mpt_v, x_mnt_v = 134.200, 135.400
    x_mpb_v, x_mnb_v = 136.600, 137.600
    y_mpt_tap, y_mnt_tap = 68.000, 66.200
    y_mpb_tap, y_mnb_tap = 64.400, 62.600
    for xv, ytap, yt, nm in ((x_mpt_v, y_mpt_tap, y_dinp_t, "mp_t"), (x_mnt_v, y_mnt_tap, y_dinn_t, "mn_t")):
        c.wire("metal3", [(xv, yt), (x_arr_l, yt)], 0.300)
        # Hop under VDRV M4 at y_vdrv_b and y_vdrv_t on M3!
        y_b_lo, y_b_hi = grid(y_vdrv_b - 1.500), grid(y_vdrv_b + 1.500)
        y_t_lo, y_t_hi = grid(y_vdrv_t - 1.500), grid(y_vdrv_t + 1.500)
        c.wire("metal4", [(xv, ytap), (xv, y_b_lo)], 0.440)
        via3_pad(c, xv, y_b_lo)
        c.wire("metal3", [(xv, y_b_lo), (xv, y_b_hi)], 0.400)
        via3_pad(c, xv, y_b_hi)
        c.wire("metal4", [(xv, y_b_hi), (xv, y_t_lo)], 0.440)
        via3_pad(c, xv, y_t_lo)
        c.wire("metal3", [(xv, y_t_lo), (xv, y_t_hi)], 0.400)
        via3_pad(c, xv, y_t_hi)
        c.wire("metal4", [(xv, y_t_hi), (xv, yt)], 0.440)
        via3_pad(c, xv, yt)
        all_nets.setdefault(nm, []).append((xv, ytap, "metal4"))
    for xv, ytap, yb, nm in ((x_mpb_v, y_mpb_tap, y_dinp_b, "mp_b"), (x_mnb_v, y_mnb_tap, y_dinn_b, "mn_b")):
        c.wire("metal3", [(xv, yb), (x_arr_l, yb)], 0.300)
        via3_pad(c, xv, yb)
        c.wire("metal4", [(xv, ytap), (xv, yb)], 0.440)
        all_nets.setdefault(nm, []).append((xv, ytap, "metal4"))

    for xv, yb, yt, nm in ((x_fp_v, y_dinp_b, y_dinp_t, "fp"), (x_fn_v, y_dinn_b, y_dinn_t, "fn")):
        for y_row_din in (yb, yt):
            via3_pad(c, grid(x_arr_r + 0.500), y_row_din)
            c.wire("metal3", [(x_arr_r, y_row_din), (grid(x_arr_r + 0.500), y_row_din)], 0.520)
            c.wire("metal4", [(grid(x_arr_r + 0.500), y_row_din), (xv, y_row_din)], 0.440)
            via3_pad(c, xv, y_row_din)
        y_f_tap = 42.800 if nm == "fp" else 41.000
        y_f_hop = 68.900
        c.wire("metal3", [(xv, y_f_hop), (xv, yt)], 0.400)
        via3_pad(c, xv, y_f_hop)
        c.wire("metal4", [(xv, y_f_tap), (xv, y_f_hop)], 0.440)
        all_nets.setdefault(nm, []).append((xv, y_f_tap, "metal4"))

    # 6. Route ALL CMOS Interconnects & Perimeter Control Ports via ManhattanRouter (y in [0.5 .. 68.9] = 77 tracks!)
    raw_drv_tracks = [grid(0.500 + 0.900 * k) for k in range(77)]  # 0.50 .. 68.90
    m3_tracks = [yt for yt in raw_drv_tracks if abs(yt - y_r0_vdd) >= 0.55]
    pref_tracks = {
        yt for yt in m3_tracks
        if (0.5 <= yt <= 5.95) or (11.0 <= yt <= 28.0) or (37.0 <= yt <= 49.0) or (58.0 <= yt <= 68.95)
    }
    router = ManhattanRouter(m3_tracks, m4_min_pitch=0.960, preferred_tracks=pref_tracks)

    # South perimeter ports (phi0..270, d0..3, db0..3 -> snap 1:1 to serializer16_5g below!)
    y_south_port = -0.400
    south_port_xs = {
        "phi0":   140.000,
        "phi90":  144.000,
        "phi180": 148.000,
        "phi270": 152.000,
        "d0":     174.000,
        "d1":     180.000,
        "d2":     186.000,
        "d3":     192.000,
        "db0":    198.000,
        "db1":    204.000,
        "db2":    210.000,
        "db3":    216.000,
    }
    south_ports: dict[str, tuple[float, float]] = {}
    for pnm, px in south_port_xs.items():
        px = grid(px)
        south_ports[pnm] = (px, y_south_port)
        all_nets.setdefault(pnm, []).append((px, y_south_port, "metal4"))

    # Connect `sw1` from LDO South port (69.0, -0.4) -> M3 at y=-1.30 -> East to x=220.6 -> M4 into ctrl_row!
    x_sw1_ldo, y_sw1_ldo = ldo_meta["sw1"]
    x_sw1_tap = 220.600
    y_sw1_bus = -1.300
    c.wire("metal4", [(x_sw1_ldo, y_sw1_bus), (x_sw1_ldo, y_sw1_ldo)], 0.440)
    via3_pad(c, x_sw1_ldo, y_sw1_bus)
    c.wire("metal3", [(x_sw1_ldo, y_sw1_bus), (x_sw1_tap, y_sw1_bus)], 0.400)
    via3_pad(c, x_sw1_tap, y_sw1_bus)
    c.wire("metal4", [(x_sw1_tap, y_sw1_bus), (x_sw1_tap, 1.400)], 0.440)
    all_nets.setdefault("sw1", []).append((x_sw1_tap, 1.400, "metal4"))

    # East perimeter control ports (`tx_ei, ffe_en, m0..m4, f0..f2`) cleanly exported on exact M3 tracks!
    east_ctrl_order = ["tx_ei", "ffe_en", "m0", "m1", "m2", "m3", "m4", "f0", "f1", "f2"]
    east_ctrl_ports: dict[str, tuple[float, float]] = {}
    pref_y_map: dict[str, float] = {
        "fp": 42.800, "fn": 41.000,
        "mp_t": y_mpt_tap, "mn_t": y_mnt_tap, "mp_b": y_mpb_tap, "mn_b": y_mnb_tap,
        "p0": 15.800, "p1": 17.600, "p2": 19.400, "p3": 21.200,
    }
    # Leave y=10.4..14.9 100% open for Xpg_5g c0..c270! Route east_ctrl cleanly in [5.0, 5.9, 22.1..27.5, 44.6, 45.5]!
    y_east_tracks = [5.000, 5.900, 22.100, 23.000, 23.900, 24.800, 25.700, 26.600, 27.500, 44.600]
    for idx, cnm in enumerate(east_ctrl_order):
        yp = y_east_tracks[idx]
        east_ctrl_ports[cnm] = (x_pad_out, yp)
        all_nets.setdefault(cnm, []).append((x_pad_out, yp, "metal3"))
        pref_y_map[cnm] = yp
    for idx, nm in enumerate(top_en_names):
        pref_y_map[nm] = top_en_taps_y[idx]

    for nm in ("phi0", "phi90", "phi180", "phi270"):
        pref_y_map[nm] = 0.500
    for idx_b, nm in enumerate(("b0", "b90", "b180", "b270")):
        pref_y_map[nm] = (2.300, 3.200, 5.000, 5.900)[idx_b]
    for idx_c, nm in enumerate(("c0", "c90", "c180", "c270")):
        pref_y_map[nm] = (10.400, 11.300, 12.200, 14.000)[idx_c]
    for idx_d, nm in enumerate(("d0", "d1", "d2", "d3", "db0", "db1", "db2", "db3")):
        pref_y_map[nm] = grid(40.100 + idx_d * 0.900)

    # Reserve CMOS power pillars and vertical M4 segments
    for y_rv, xs_st in (
        (y_r0_vdd, cmos_vdd_pillars), (y_r1_vdd, cmos_vdd_pillars), (y_r2_vdd, cmos_vdd_pillars),
        (y_r1_vss, cmos_vss_pillars), (y_r2_vss, cmos_vss_pillars),
    ):
        for xp in xs_st:
            for yt in m3_tracks:
                if abs(yt - y_rv) <= 1.350:
                    router.reserve_m3_span(yt, grid(xp - 1.500), grid(xp + 1.500), "__cmos_pwr__")
            for dx_r in (-1.000, -0.500, 0.000, +0.500, +1.000):
                router.reserve_m4_seg(grid(xp + dx_r), grid(y_rv - 1.350), grid(y_rv + 1.350), "__cmos_pwr__")
    for xp in cmos_vss_pillars:
        for yt in m3_tracks:
            if yt <= y_r0_vss + 1.350:
                router.reserve_m3_span(yt, grid(xp - 1.500), grid(xp + 1.500), "__r0_vss_p__")
        for dx_r in (-1.000, -0.500, 0.000, +0.500, +1.000):
            router.reserve_m4_seg(grid(xp + dx_r), 0.000, grid(y_r0_vss + 1.350), "__r0_vss_p__")
    for yt in m3_tracks:
        if yt <= y_r2_vss + 1.0:
            router.reserve_m3_pad(x_pwr_l, yt, "__vss_l__")
    router.reserve_m4_seg(x_fp_v, 42.800, 68.900, "fp")
    router.reserve_m4_seg(x_fn_v, 41.000, 68.900, "fn")
    router.reserve_m4_seg(x_mpt_v, y_mpt_tap, y_dinp_t, "mp_t")
    router.reserve_m4_seg(x_mnt_v, y_mnt_tap, y_dinn_t, "mn_t")
    router.reserve_m4_seg(x_mpb_v, y_mpb_tap, y_dinp_b, "mp_b")
    router.reserve_m4_seg(x_mnb_v, y_mnb_tap, y_dinn_b, "mn_b")
    for rx, ry1, ry2, rnm in bot_en_reserve:
        router.reserve_m4_seg(rx, ry1, ry2, rnm)
    for idx, nm in enumerate(top_en_names):
        y_tap = top_en_taps_y[idx]
        router.reserve_m4_seg(top_en_xs[nm], y_tap, y_top_en_hop, nm)
    router.pre_register_nets(all_nets)

    hs_prio = {"phi0", "phi90", "phi180", "phi270", "b0", "b90", "b180", "b270", "c0", "c90", "c180", "c270", "p0", "p1", "p2", "p3", "mp_t", "mn_t", "mp_b", "mn_b", "fp", "fn"}
    prio = set(east_ctrl_order) | set(top_en_names)
    net_order = sorted(
        all_nets.items(),
        key=lambda kv: (
            0 if kv[0] in hs_prio else (1 if kv[0] in prio else (2 if any(p[2] == "metal4" for p in kv[1]) else 3)),
            max(p[0] for p in kv[1]) - min(p[0] for p in kv[1]),
        ),
    )
    for net_name, plist in net_order:
        router.route_net(c, net_name, plist, pref_y=pref_y_map.get(net_name))

    port_locs = {
        **{k: ("metal4", *south_ports[k]) for k in ("d0", "d1", "d2", "d3", "db0", "db1", "db2", "db3", "phi0", "phi90", "phi180", "phi270")},
        **{k: ("metal3", *east_ctrl_ports[k]) for k in east_ctrl_order},
        "sw0":   ("metal4", *ldo_meta["sw0"]),
        "sw1":   ("metal4", *ldo_meta["sw1"]),
        "vbg":   ("metal2", *ldo_meta["vbg"]),
        "pad_p": ("metal4", x_pad_out, y_padp_t),
        "pad_n": ("metal4", x_pad_out, y_seam),
        "vdrv":  ("metal5", x_vdrv_sp, y_vdrv_t),
        "vdd":   ("metal5", x_vdd_sp,  y_vdd_t1),
        "vss":   ("metal5", 0.000,     y_vss_m5_bot),
    }

    if add_ports:
        order = [
            "d0", "d1", "d2", "d3", "db0", "db1", "db2", "db3",
            "phi0", "phi90", "phi180", "phi270",
            "m0", "m1", "m2", "m3", "m4", "f0", "f1", "f2", "ffe_en",
            "sw0", "sw1", "tx_ei",
            "vbg", "pad_p", "pad_n", "vdrv", "vdd", "vss",
        ]
        for pnm in order:
            lyr, px, py = port_locs[pnm]
            c.port(pnm, lyr, px, py)

    return c, {
        "ports": port_locs,
        "south_ports": south_ports,
        "x_vdd_e": x_vdd_e,
        "x_vdd_m5_e": x_vdd_m5_e,
        "x_vss_m5_e": x_vss_m5_e,
        "x_vdd_sp": x_vdd_sp,
        "x_vdrv_sp": x_vdrv_sp,
        "y_r0_vdd": y_r0_vdd,
        "y_vss_m5_bot": y_vss_m5_bot,
        "y_north_edge": y_north_edge,
        "y_vdd_t1": y_vdd_t1,
        "y_vdrv_t": y_vdrv_t,
    }


# ---------------------------------------------------------------------------
# 5. Complete Integrated 16:1 5.0 Gb/s TX Top (`serdes_tx_sst_top_v6_pdk`, 41 ports)
# ---------------------------------------------------------------------------

def build_sst_top_v6(cache: PdkCache, add_ports: bool = True) -> tuple[Cell, dict]:
    """Assemble integrated 16:1 5.0 Gb/s Variable-Swing SST TX Top (`serdes_tx_sst_top_v6_pdk`, 41 ports)."""
    c = Cell()
    drv_cell, drv_meta = build_sst_driver_v6(cache, add_ports=False)
    # Align serializer16_5g (~256 x 51.6 um) right beneath the East CMOS bay (x in [120..376])!
    # That leaves x=[67..70] (`sw0, sw1`) 100% West & clear of serializer16_5g!
    dx_ser = 126.000
    north_pin_xs = {k: grid(x - dx_ser) for k, (x, _) in drv_meta["south_ports"].items()}
    ser_cell, ser_meta = v5b.build_sst_serializer16_5g(cache, add_ports=False, north_pin_xs=north_pin_xs)

    y_ser_north = -6.800
    dy_ser = grid(y_ser_north - ser_meta["y_north_port"])
    c.include(drv_cell, dx=0.0, dy=0.0)
    c.include(ser_cell, dx=dx_ser, dy=dy_ser)

    # Straight vertical M4 stitch from serializer north outputs -> driver south inputs (ZERO jog!)
    for nm, (px, py_drv) in drv_meta["south_ports"].items():
        c.wire("metal4", [(px, y_ser_north), (px, py_drv)], 0.520)

    # Export phi0..phi270 cleanly West to x=0.000 on M3 in the gap y in [-5.8..-2.2] (strictly below sw1 M3 at y=-1.3!)
    x_west_port = 0.000
    phi_ports: dict[str, tuple[float, float]] = {}
    for idx, nm in enumerate(("phi0", "phi90", "phi180", "phi270")):
        yp = grid(-5.800 + idx * 1.100)
        xp = drv_meta["south_ports"][nm][0]
        via3_pad(c, xp, yp)
        c.rect("metal3", x_west_port, grid(yp - 0.220), grid(xp + 0.220), grid(yp + 0.220))
        phi_ports[nm] = (x_west_port, yp)

    # Extend `sw0` & `sw1` straight South on M4 down to serializer South perimeter!
    y_bot_port = grid(dy_ser + ser_meta["y_south_port"])
    sw_ports: dict[str, tuple[float, float]] = {}
    for snm in ("sw0", "sw1"):
        _, sx, sy = drv_meta["ports"][snm]
        c.wire("metal4", [(sx, y_bot_port), (sx, sy)], 0.440)
        sw_ports[snm] = (sx, y_bot_port)

    # Stitch VSS (serializer West M5 -> driver bottom M5 bus at y=1.500; fill notch cleanly to LDO pillar x=115.6..125.0!)
    x_ser_vss_m5 = grid(dx_ser + ser_meta["x_vss_m5_w"])
    y_ser_vss_hi = grid(dy_ser + ser_meta["vss_ys"][-1])
    y_ldo_vss_m5 = drv_meta["y_vss_m5_bot"]
    c.wire("metal5", [(x_ser_vss_m5, y_ser_vss_hi), (x_ser_vss_m5, y_ldo_vss_m5)], 2.200)
    c.rect("metal5", 115.600, 0.200, 125.400, 2.800)

    # Stitch VDD (serializer East M5 -> driver East M5 VDD spine x_vdd_m5_e, y=-3.2 cleanly clears VSS M5 bottom y=0.4!)
    x_ser_vdd_m5 = grid(dx_ser + ser_meta["x_vdd_m5_e"])
    y_ser_vdd_hi = grid(dy_ser + ser_meta["vdd_ys"][-1])
    x_drv_vdd_m5_e = drv_meta["x_vdd_m5_e"]
    c.wire("metal5", [(x_ser_vdd_m5, y_ser_vdd_hi), (x_ser_vdd_m5, -3.200), (x_drv_vdd_m5_e, -3.200), (x_drv_vdd_m5_e, 1.000)], 2.400)

    # Extend vdd & vdrv M5/M4 cleanly to North perimeter `y_north_edge`
    y_north = drv_meta["y_north_edge"]
    x_vdd_sp = drv_meta["x_vdd_sp"]
    x_vdrv_sp = drv_meta["x_vdrv_sp"]
    c.wire("metal5", [(x_vdd_sp, drv_meta["y_vdd_t1"]), (x_vdd_sp, y_north)], 2.200)
    c.wire("metal4", [(x_vdrv_sp, drv_meta["y_vdrv_t"]), (x_vdrv_sp, y_north)], 2.000)

    port_locs: dict[str, tuple[str, float, float]] = {}
    for i in range(16):
        px, py = ser_meta["south_ports"][f"din{i}"]
        port_locs[f"din{i}"] = ("metal4", grid(px + dx_ser), grid(py + dy_ser))
    for nm in ("phi0", "phi90", "phi180", "phi270"):
        port_locs[nm] = ("metal3", *phi_ports[nm])
    for nm in ("rst_n", "clk500_out", "clk250_out"):
        px, py = ser_meta["south_ports"][nm]
        port_locs[nm] = ("metal4", grid(px + dx_ser), grid(py + dy_ser))
    for nm in ("m0", "m1", "m2", "m3", "m4", "f0", "f1", "f2", "ffe_en", "tx_ei", "pad_p", "pad_n"):
        port_locs[nm] = drv_meta["ports"][nm]
    for nm in ("sw0", "sw1"):
        port_locs[nm] = ("metal4", *sw_ports[nm])
    port_locs["vbg"]  = drv_meta["ports"]["vbg"]
    port_locs["vdrv"] = ("metal4", x_vdrv_sp, y_north)
    port_locs["vdd"]  = ("metal5", x_vdd_sp,  y_north)
    port_locs["vss"]  = ("metal5", x_west_port, y_ldo_vss_m5)

    if add_ports:
        order = (
            [f"din{i}" for i in range(16)]
            + ["phi0", "phi90", "phi180", "phi270", "rst_n"]
            + ["m0", "m1", "m2", "m3", "m4", "f0", "f1", "f2", "ffe_en"]
            + ["sw0", "sw1", "tx_ei"]
            + ["vbg", "pad_p", "pad_n", "vdrv", "clk500_out", "clk250_out", "vdd", "vss"]
        )
        for pnm in order:
            lyr, px, py = port_locs[pnm]
            c.port(pnm, lyr, px, py)

    return c, {"ports": port_locs, "dy_ser": dy_ser, "dx_ser": dx_ser}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--only", nargs="*", help="Subset of cells to build & sign off")
    ap.add_argument("--skip-png", action="store_true")
    args = ap.parse_args()

    VARIANT_DIR.mkdir(parents=True, exist_ok=True)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    cache = PdkCache(RESULTS_DIR / "_pdk_cache")

    specs = [
        ("sst_slice_unit_v6_pdk", "sst_slice_unit_5g_v6",
         lambda: build_sst_slice_unit_v6(cache, add_ports=True),
         ["pad_p", "pad_n", "vdrv", "din_p", "din_n", "vdd", "vss"], 120),
        ("sst_vdrv_ldo_v6_pdk", "sst_vdrv_ldo_v6",
         lambda: build_sst_vdrv_ldo_v6(cache, add_ports=True),
         ["vdrv", "vbg", "sw0", "sw1", "vdd", "vss"], 180),
        ("serdes_tx_sst_driver_v6_pdk", "serdes_tx_sst_driver_5g_v6",
         lambda: build_sst_driver_v6(cache, add_ports=True),
         ["pad_p", "pad_n", "vdrv", "vdd", "vss", "phi0", "sw0", "sw1", "tx_ei"], 420),
        ("serdes_tx_sst_top_v6_pdk", "serdes_tx_sst_top_5g_v6",
         lambda: build_sst_top_v6(cache, add_ports=True),
         ["pad_p", "pad_n", "vdrv", "vdd", "vss", "phi0", "clk500_out", "clk250_out"], 600),
    ]
    if args.only:
        only_set = set(args.only)
        specs = [s for s in specs if s[0] in only_set]

    summary: dict[str, dict] = {}
    for cell_name, src_subckt, builder, rc_watch_nets, timeout_s in specs:
        mag_path = VARIANT_DIR / f"{cell_name}.mag"
        ref_path = VARIANT_DIR / f"{cell_name}_ref.spice"
        review_dir = RESULTS_DIR / "review" / cell_name
        print(f"\n=== Building & Signing Off {cell_name} (from {src_subckt}) ===", flush=True)
        cell, meta = builder()
        cell.write(mag_path)
        expected_ports = generate_ref_spice_v6(src_subckt, cell_name, ref_path)
        rev = slc.run_independent_review(mag_path, ref_path, review_dir, timeout_s=timeout_s)
        chk = v4b._parse_check_log(review_dir / "check.log")
        fp = v4b._count_floating_poly(mag_path)
        lvs_txt = (review_dir / f"{cell_name}_lvs.log").read_text() if (review_dir / f"{cell_name}_lvs.log").exists() else ""
        lvs_match = "Circuits match uniquely" in lvs_txt
        lvs_prop_err = "Property errors were found" in lvs_txt
        w_um, h_um = round(rev["size_um"][0], 3), round(rev["size_um"][1], 3)
        pcaps = rev.get("parasitics", {}).get("port_caps_fF", {})
        key_caps = {k: pcaps[k] for k in rc_watch_nets if k in pcaps}
        png_path = VARIANT_DIR / f"{cell_name}.png"
        if not args.skip_png:
            slc.render_png_plot_mag(mag_path, png_path)
        summary[cell_name] = {
            "cell": cell_name,
            "source_subckt": src_subckt,
            "mag": str(mag_path.relative_to(slc.REPO)),
            "ref_spice": str(ref_path.relative_to(slc.REPO)),
            "png": str(png_path.relative_to(slc.REPO)) if not args.skip_png else None,
            "pex_spice": str((review_dir / f"{cell_name}_pex.spice").relative_to(slc.REPO)),
            "rcx_spice": str((review_dir / f"{cell_name}_rcx.spice").relative_to(slc.REPO)),
            "width_um": w_um,
            "height_um": h_um,
            "area_um2": round(w_um * h_um, 2),
            "expected_port_count": len(expected_ports),
            "exported_port_count": len(rev["ports"]),
            "physical_passed": rev["physical_passed"],
            "drc_total": chk["drc_total"],
            "floating_poly": fp,
            "lvs_match": lvs_match,
            "lvs_property_errors": lvs_prop_err,
            "rc_devices_preserved": rev.get("rc", {}).get("devices_preserved", False),
            "key_port_caps_fF": key_caps,
            "merged_device_count": chk["merged_device_count"],
            "net_count": chk["net_count"],
        }
        print(
            f"  RESULT {cell_name}: {w_um:.2f}x{h_um:.2f}um ({w_um*h_um:,.1f}um^2) | "
            f"DRC={chk['drc_total']} FP={fp} LVS={lvs_match} prop_err={lvs_prop_err} | "
            f"ports={len(rev['ports'])}/{len(expected_ports)} phys={rev['physical_passed']} rc_ok={summary[cell_name]['rc_devices_preserved']}",
            flush=True,
        )

    if not args.only:
        out_json = VARIANT_DIR / "summary.json"
        out_json.write_text(json.dumps({"variant": "v6_pdk", "pdk": "sky130A", "cells": summary}, indent=2) + "\n")
        print(f"\nWrote {out_json}", flush=True)


if __name__ == "__main__":
    main()
