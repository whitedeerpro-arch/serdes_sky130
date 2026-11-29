#!/usr/bin/env python3
"""SKY130A PDK Physical Layout Builder & Signoff Suite for TX v6 R2 Compact Core (LDO-Decoupled).

Builds, signs off (Magic full-rule DRC=0, FP=0, Netgen LVS=MATCH with 0 property errors,
independent `verification/layout/review_cell.py --rc` CPEX + native RCX), renders PNGs,
and writes `tx_core_summary.json` for:
  1. `serdes_tx_sst_driver_v6_core_pdk` (28 ports, LDO-decoupled, flat North seam for R2 slim-strip LDO)
  2. `serdes_tx_sst_top_v6_core_pdk`    (39 ports, W <= 276 um, H <= 218 um, >= 37 um Y savings vs Rev4 v6_pdk)

Preserves 100% VERBATIM by direct import:
  - `build_sst_slice_unit_v6` (30 TG slices, 2x15 face-to-face mirrored)
  - `v5b.build_sst_serializer16_5g` (5.0 Gb/s hardened 16:4 serializer)
  - `v5b._build_pulsegen_5g_row`, `v6b._build_ctrl_row_v6`, and Rev4 `v6b._build_mux4_5g_v6_row`

Strictly isolated under `analog/tx/sst/layout/variants/v6_r2_pdk/` (ONLY `*v6_core_pdk*` + `tx_core_summary.json`)
and `results/layout/tx_sst_v6_r2_pdk/tx_core/`. Never modifies frozen v4/v5/v6 files or sibling LDO strip files!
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
    grid,
    via2_clean,
    via3_pad,
    via3_array,
    via4_array,
)
import sst_cmos_cells as scc  # noqa: E402
import build_tx_sst_v4_pdk as v4b  # noqa: E402
import build_tx_sst_v5_pdk as v5b  # noqa: E402
import build_tx_sst_v6_pdk as v6b  # noqa: E402

VARIANT_DIR = HERE / "variants" / "v6_r2_pdk"
RESULTS_DIR = slc.REPO / "results" / "layout" / "tx_sst_v6_r2_pdk" / "tx_core"

# ---------------------------------------------------------------------------
# Stage 1 Design Intent Contract (structured metadata for signoff/handoff)
# ---------------------------------------------------------------------------
DESIGN_INTENT = {
    "variant": "v6_r2_core_pdk",
    "signal_flow": "S->N data (din0..15 -> ser16 -> d/db -> Row1/2 MUX -> 2x15 SST array -> E pad_p/n); W->E 4-ph clocks",
    "matching_tier": "RF_1D_MIRROR (verbatim 2x15 v6 TG slice array + double-spaced >=1.8 um pitch HS pre-driver tracks)",
    "budget_um": {"max_W": 276.0, "max_H": 218.0},
    "north_seam": "Flat unobstructed y_north_edge exposing M5 vdrv (West), M5 vdd (West+East), M5 vss (East), M3 sw1 (NW)",
    "verbatim_blocks": [
        "build_tx_sst_v6_pdk.build_sst_slice_unit_v6",
        "build_tx_sst_v6_pdk._build_mux4_5g_v6_row",
        "build_tx_sst_v6_pdk._build_ctrl_row_v6",
        "build_tx_sst_v5_pdk._build_pulsegen_5g_row",
        "build_tx_sst_v5_pdk.build_sst_serializer16_5g",
    ],
}


# ---------------------------------------------------------------------------
# Exact LVS Reference Netlist Generator for Core (Omitting Xldo)
# ---------------------------------------------------------------------------

def generate_ref_spice_v6_core(
    top_src_subckt: str,
    top_out_subckt: str,
    out_path: Path,
    param_overrides: dict[str, float] | None = None,
) -> list[str]:
    """Flatten frozen v6 SPICE hierarchy while omitting `Xldo` (and dropping unused `sw0`/`vbg` ports)."""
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
    omitted_ports = {"sw0", "vbg"}
    top_ports = [p for p in top_def["ports"] if p not in omitted_ports]
    lines: list[str] = [
        f"* Exact flattened LVS reference netlist for {top_out_subckt}",
        f"* Source subckt: {top_src_subckt} with Xldo omitted (R2 LDO-decoupled TX v6 core)",
        f".subckt {top_out_subckt} " + " ".join(top_ports),
    ]
    dev_idx = 0

    def expand(sub_name: str, port_map: dict[str, str], env: dict[str, float], prefix: str) -> None:
        nonlocal dev_idx
        sdef = subckts[sub_name]
        local_env = {k: slc._eval_expr(v, env) for k, v in sdef["defaults"].items()}
        local_env.update(env)

        for inst_name, conns, model, ov in sdef["insts"]:
            if sub_name == "serdes_tx_sst_driver_5g_v6" and inst_name.lower() == "xldo":
                continue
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
    init_pmap = {p: p for p in top_def["ports"]}
    expand(top_src_subckt, init_pmap, init_env, "t")
    lines.append(f".ends {top_out_subckt}")
    lines.append("")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines))
    return top_ports


# ---------------------------------------------------------------------------
# 1. Y-Compressed, LDO-Decoupled TX v6 Core Driver (`serdes_tx_sst_driver_v6_core_pdk`, 28 ports)
# ---------------------------------------------------------------------------

def build_sst_driver_v6_core(cache: PdkCache, add_ports: bool = True) -> tuple[Cell, dict]:
    """Build Y-compressed, LDO-decoupled `serdes_tx_sst_driver_v6_core_pdk` (28 ports).

    Pareto-winning R2 compact floorplan (no West LDO wing, abutted R0/MX/R0 CMOS rows):
      - X origin at 0.0: West power/HS corridor [0..11.4], 15 slices [11.4..246.2], East corridor [246.2..273.2]
      - CMOS 3-row zone (R0/MX/R0 abutted, shared VDD@12.2 & VSS@22.4, over-the-cell M3 routing):
          * Row 0 (R0, y=2.0..12.2):  Xpg_5g (West) + X-mirrored ctrl_row_v6 (East -> short east_ctrl & top_en!)
          * Row 1 (MX, y=12.2..22.4): Xmux_f_v6 (East-aligned, sharing VDD@12.2 & VSS@22.4!)
          * Row 2 (R0, y=22.4..32.6): Xmux_m_v6 (West-aligned mirrored, sharing VSS@22.4!)
      - All high-speed 5G/2.5G/1.25G tracks (`p0..p3`, `mp_t/mn_t/mp_b/mn_b`, `fp/fn`) strictly double-spaced
        (`>= 1.80 um` pitch) with explicit guard-track reservations!
      - Top_En halo compressed to <= 10.7 um via planar nested M3 elbows (`ef1/pfa1` exit straight East on
        `y_en_t_bus/y_enp_t_bus`, only 6 stacked static tracks at 0.80 um pitch!).
      - Flat unobstructed North seam at `y_north_edge = 160.000` exposing M5 `vdrv`, M5 `vdd` (W+E),
        M5 `vss` (E), and M3 `sw1` (NW) for zero-overhead top-seam mating with `sst_vdrv_ldo_v6_strip_pdk`.
    """
    c = Cell()
    row = scc.ROW_DRV  # H = 10.200 um

    # --- 1. Core X Grid (x in [0.000 .. 273.200] -> W <= 276 um!) ---
    x_west_edge = 0.000
    x_sw1_w     = 0.600   # M3 static sw1 vertical to North-West seam (strictly under vdrv M5!)
    x_vdrv_sp   = 1.500   # M5 [0.40..2.60], M4 [0.50..2.50]
    x_vdd_sp    = 5.400   # M5 [4.30..6.50] (1.70 um M5 gap > 1.60 DRC), via4 M4 [4.35..6.45]
    x_mpt_v     = 7.400   # M4 vertical to Top Main din_p (0.69 um clear of vdd via4!)
    x_mnt_v     = 8.600   # 1.20 um pitch
    x_mpb_v     = 9.700   # below array only
    x_mnb_v     = 10.700  # below array only
    x_pwr_l     = 8.400   # West CMOS VSS M3 spine (strictly y in [0.50..22.40], well below mp/mn >= 31.2!)

    x_arr_l     = 11.400
    slice_cell, smeta = v6b.build_sst_slice_unit_v6(cache, add_ports=False)
    pitch = smeta["pitch_x"]     # 15.600
    hx = smeta["half_x"]         # 7.800
    gap_mf = 0.800

    def col_cx(col_idx: int, split_after: int) -> float:
        extra = gap_mf if col_idx > split_after else 0.0
        return grid(x_arr_l + hx + col_idx * pitch + extra)

    # Exact Rev4 bank column allocation:
    #   Top (15): m3(0:8), m2(8:12), m0(12:13) | gap | f1(13:15)
    #   Bot (15): m4(0:8), m1(8:10) | gap | f2(10:14), f0(14:15)
    top_cxs = [col_cx(i, 12) for i in range(15)]
    bot_cxs = [col_cx(i, 9)  for i in range(15)]
    x_arr_r = grid(top_cxs[-1] + hx)  # 246.200

    # --- 2. Abutted 3-Row CMOS Zone (`R0 / MX / R0`, shared VDD@12.2 & VSS@22.4) ---
    x_cmos0  = x_arr_l                 # 11.400
    x_cmos_l = grid(x_cmos0 - 0.800)   # 10.600
    x_cmos_r = x_arr_r                 # 246.200

    y_vss_m5_bot = 0.500               # M5 [-0.60..+1.60]
    y_r0_vss = 2.000                   # Row 0 (R0):  2.00 .. 12.20
    y_r0_vdd = grid(y_r0_vss + row.height)        # 12.200 (SHARED Row 0 & Row 1 VDD!)
    y_r1_vss = grid(y_r0_vss + 2.0 * row.height)  # 22.400 (SHARED Row 1 & Row 2 VSS!)
    y_r2_vss = y_r1_vss                           # 22.400
    y_r2_vdd = grid(y_r2_vss + row.height)        # 32.600 (Row 2 VDD!)

    pg_cell, pg_nets, pg_w = v5b._build_pulsegen_5g_row(cache)
    ct_cell, ct_nets, ct_w = v6b._build_ctrl_row_v6(cache)
    mf_cell, mf_nets, mf_w = v6b._build_mux4_5g_v6_row(
        cache, is_main=False,
        d_names=("db3", "db0", "db1", "db2"), db_names=("d3", "d0", "d1", "d2"),
        en_net="ffe_act", out_p_net="fp", out_n_net="fn", slot_order=(3, 2, 1, 0),
    )
    mm_cell, mm_nets, mm_w = v6b._build_mux4_5g_v6_row(
        cache, is_main=True,
        d_names=("d0", "d1", "d2", "d3"), db_names=("db0", "db1", "db2", "db3"),
        en_net=None, out_p_net=("mp_t", "mp_b"), out_n_net=("mn_t", "mn_b"), slot_order=(3, 2, 1, 0),
    )

    x_ct_r = grid(x_cmos_r - 1.600)          # 244.600 (ct mirrored X -> spans [141.00 .. 244.60], 54 um East of pg!)
    x_mf_l = grid(x_cmos_r - 14.000 - mf_w)  # 129.540 (clears ct ef2..em0 [195..229] of mf input block -> 0 M4 clash!)
    x_mm_r = grid(x_cmos0 + mm_w + 1.400)    # 191.380 (mm mirrored X -> spans [12.80 .. 191.38])
    assert x_cmos0 + pg_w + 4.0 < x_ct_r - ct_w, "Row 0 pg/ct overlap!"
    assert x_mf_l >= x_cmos0 + 1.0 and x_mm_r <= x_cmos_r - 1.0

    all_nets: dict[str, list[tuple[float, float, str]]] = {}

    def merge_pins(pmap: dict[str, list[tuple[float, float, str]]]) -> None:
        for net, pts in pmap.items():
            all_nets.setdefault(net, []).extend(pts)

    # Row 0 (R0): Xpg_5g (West) + X-mirrored ctrl_row_v6 (East -> slashes east_ctrl & top_en congestion!)
    r0_cell = Cell()
    r0_pins: dict[str, list[tuple[float, float, str]]] = {}
    for net, pts in v5b._add_row_transformed(r0_cell, pg_cell, pg_nets, 0.0, 0.0, False, False).items():
        r0_pins.setdefault(net, []).extend(pts)
    for net, pts in v5b._add_row_transformed(r0_cell, ct_cell, ct_nets, grid(x_ct_r - x_cmos0), 0.0, False, True).items():
        r0_pins.setdefault(net, []).extend(pts)
    scc.finish_cmos_row(r0_cell, row, grid(x_cmos_l - x_cmos0), grid(x_cmos_r - x_cmos0), tap_pitch=1.6)
    merge_pins(v5b._add_row_transformed(c, r0_cell, r0_pins, x_cmos0, y_r0_vss, False, False))

    # Row 1 (MX): Xmux_f_v6 (East-aligned, shares VDD@12.20 with Row 0 & VSS@22.40 with Row 2!)
    r1_cell = Cell()
    r1_mf_pins = v5b._add_row_transformed(r1_cell, mf_cell, mf_nets, grid(x_mf_l - x_cmos0), 0.0, False, False)
    scc.finish_cmos_row(r1_cell, row, grid(x_cmos_l - x_cmos0), grid(x_cmos_r - x_cmos0), tap_pitch=1.6)
    merge_pins(v5b._add_row_transformed(c, r1_cell, r1_mf_pins, x_cmos0, y_r1_vss, True, False))

    # Row 2 (R0): Xmux_m_v6 (West-aligned mirrored -> mn_b/mn_t/mp_b/mp_t exit cleanly West!)
    r2_cell = Cell()
    r2_mm_pins = v5b._add_row_transformed(r2_cell, mm_cell, mm_nets, grid(x_mm_r - x_cmos0), 0.0, False, True)
    scc.finish_cmos_row(r2_cell, row, grid(x_cmos_l - x_cmos0), grid(x_cmos_r - x_cmos0), tap_pitch=1.6)
    merge_pins(v5b._add_row_transformed(c, r2_cell, r2_mm_pins, x_cmos0, y_r2_vss, False, False))

    # Low-R M2 over-straps directly atop ALL 4 shared CMOS M1 power rails (y_r0_vss, y_r0_vdd, y_r1_vss, y_r2_vdd)
    for y_rail, is_vss in (
        (y_r0_vss, True),
        (y_r0_vdd, False),
        (y_r1_vss, True),
        (y_r2_vdd, False),
    ):
        x_l_start = x_pwr_l if (is_vss and y_rail == y_r0_vss) else x_cmos_l
        c.wire("metal1", [(x_l_start, y_rail), (x_cmos_r, y_rail)], 0.540)
        c.wire("metal2", [(x_l_start, y_rail), (x_cmos_r, y_rail)], 1.000)
        v1_pitch = 2.0 if is_vss else 2.4
        n_v1 = max(2, int((x_cmos_r - x_cmos_l) // v1_pitch) + 1)
        for i in range(n_v1 + 1):
            vx = grid(x_cmos_l + 0.400 + (x_cmos_r - x_cmos_l - 0.800) * i / n_v1)
            c.via1(vx, y_rail)
    # Tie West end of y_r0_vss directly down to bottom M5 VSS bus (no vertical M3 wall blocking y=3..21!)
    c.via1(x_pwr_l, y_r0_vss)
    via2_clean(c, x_pwr_l, y_r0_vss)
    c.wire("metal3", [(x_pwr_l, y_vss_m5_bot), (x_pwr_l, y_r0_vss)], 1.000)
    via3_array(c, x_pwr_l, y_vss_m5_bot, nx=2, ny=1)
    via4_array(c, x_pwr_l, y_vss_m5_bot, nx=1, ny=1)

    # --- 3. 30-Slice Face-to-Face Mirrored Array (`2 x 15` verbatim TG v6 slices!) ---
    y_seam  = 98.400
    y_row_t = grid(y_seam + 6.400)   # 104.800
    y_row_b = grid(y_seam - 6.400)   # 92.000 -> bot y_en_b_pin = 42.590 (9.99 um above Row 2 VDD 32.60!)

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

    # --- 4. East Corridor (`x in [246.2 .. 273.2]`): Pad_p/n, FFE Din, Planar Nested Top-En, VDD/VSS M5 ---
    y_padp_t = grid(y_row_t + smeta["y_pad_p"])   # 99.875
    y_padn_t = grid(y_row_t + smeta["y_pad_n"])   # 97.515
    y_padn_b = grid(y_row_b - smeta["y_pad_n"])   # 96.085
    y_padp_b = grid(y_row_b - smeta["y_pad_p"])   # 93.725

    x_e_base = grid(max(x_arr_r, x_cmos_r))       # 246.200
    x_padn_j = grid(x_e_base + 1.200)             # 247.400
    x_vdd_e  = grid(x_e_base + 2.800)             # 249.000
    x_padp_j = grid(x_e_base + 5.400)             # 251.600
    x_fn_v   = grid(x_e_base + 7.400)             # 253.600
    x_fp_v   = grid(x_e_base + 8.800)             # 255.000 (1.40 um pitch!)
    # Planar nested East-corridor order (West->East): ef1/pfa1 exit straight East on y_en_t/enp_t (0 stacked tracks!),
    # remaining 6 stack at 0.80 um pitch -> ZERO crossings!
    top_en_names = ["ef1", "pfa1", "em0", "pm0", "em2", "pm2", "em3", "pm3"]
    top_en_xs = {nm: grid(x_fp_v + 1.400 + 1.000 * idx) for idx, nm in enumerate(top_en_names)}  # 256.4..263.4
    x_vss_m5_e = grid(top_en_xs["pm3"] + 2.800)   # 266.200
    x_vdd_m5_e = grid(x_vss_m5_e + 4.400)         # 270.600
    x_pad_out  = grid(x_vdd_m5_e + 2.600)         # 273.200

    # Pad_n (M4 U-bridge -> flush East out at x_pad_out, y_seam)
    c.wire("metal4", [(x_arr_r, y_padn_t), (x_padn_j, y_padn_t), (x_padn_j, y_padn_b), (x_arr_r, y_padn_b)], 0.800)
    c.rect("metal4", x_padn_j, grid(y_seam - 0.500), x_pad_out, grid(y_seam + 0.500))

    # Pad_p (M4 -> M5 vertical hop over pad_n -> flush East out at x_pad_out, y_padp_t)
    c.wire("metal4", [(x_arr_r, y_padp_t), (x_padp_j, y_padp_t)], 0.800)
    c.wire("metal4", [(x_arr_r, y_padp_b), (x_padp_j, y_padp_b)], 0.800)
    via4_array(c, x_padp_j, y_padp_t, nx=1, ny=1)
    via4_array(c, x_padp_j, y_padp_b, nx=1, ny=1)
    c.wire("metal5", [(x_padp_j, y_padp_b), (x_padp_j, y_padp_t)], 1.800)
    c.rect("metal4", x_padp_j, grid(y_padp_t - 0.500), x_pad_out, grid(y_padp_t + 0.500))

    # --- 5. Top-Row Enable Halo (Compressed <= 10.4 um above y_vdd_t1!) ---
    y_en_t_pin  = grid(y_row_t + smeta["y_en_port"])  # 153.410
    y_en_t_bus  = grid(y_en_t_pin + 0.950)            # 154.360 (ef1 exits straight East!)
    y_enp_t_bus = grid(y_en_t_pin + 1.850)            # 155.260 (pfa1 exits straight East!)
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
            c.wire("metal3", [(en_xs[0], y_en_t_bus), (en_xs[-1], y_en_t_bus)], 0.360)
        top_bank_taps[en_n] = (en_xs[-1], y_en_t_bus)

        enp_xs = [grid(cx + smeta["x_enp_pin"]) for cx in cxs]
        for ex in enp_xs:
            c.wire("metal4", [(ex, y_en_t_pin), (ex, y_enp_t_bus)], 0.440)
            via3_pad(c, ex, y_enp_t_bus)
        if len(enp_xs) > 1:
            c.wire("metal3", [(enp_xs[0], y_enp_t_bus), (enp_xs[-1], y_enp_t_bus)], 0.360)
        top_bank_taps[enp_n] = (enp_xs[-1], y_enp_t_bus)

    # Route all 8 Top-row bank taps East -> South on M3 down to y_top_en_hop = 41.500, then hop to M4!
    # Below y_top_en_hop, top_en trunks run on M4 so ALL East control pins cross cleanly underneath on M3!
    y_top_en_hop = 41.500
    # Choose clean target tracks strictly disjoint from East control & HS double-spaced tracks!
    top_en_taps_y = {
        "ef1":  39.850,
        "pfa1": 38.950,
        "pm0":  35.350,
        "pm2":  34.450,
        "pm3":  31.200,
        "em3":  25.250,
        "em2":  24.350,
        "em0":  23.450,
    }
    stacked_top_en = ["em0", "pm0", "em2", "pm2", "em3", "pm3"]
    for nm in top_en_names:
        xt = top_en_xs[nm]
        bx, by = top_bank_taps[nm]
        if nm in ("ef1", "pfa1"):
            # Straight East on y_en_t_bus / y_enp_t_bus (ZERO stacked tracks above!)
            c.wire("metal3", [(bx, by), (xt, by), (xt, y_top_en_hop)], 0.340)
        else:
            sidx = stacked_top_en.index(nm)
            y_turn = grid(y_enp_t_bus + 0.900 + 0.780 * sidx)  # 156.16 .. 160.06 (0.78 um pitch!)
            c.wire("metal3", [(xt, y_top_en_hop), (xt, y_turn), (bx, y_turn)], 0.340)
            via3_pad(c, bx, y_turn)
            c.wire("metal4", [(bx, by), (bx, y_turn)], 0.440)
        y_tap = top_en_taps_y[nm]
        via3_pad(c, xt, y_top_en_hop)
        c.wire("metal4", [(xt, y_tap), (xt, y_top_en_hop)], 0.440)
        all_nets.setdefault(nm, []).append((xt, y_tap, "metal4"))

    y_north_edge = grid(y_enp_t_bus + 0.900 + 0.780 * (len(stacked_top_en) - 1) + 0.440)  # 160.500 exact!

    # --- 6. ZERO-CROSSING M5 POWER PLAN (All 3 rails cleanly exposed at flat y_north_edge!) ---
    y_vdrv_t = grid(y_row_t + smeta["y_vdrv"])       # 114.760
    y_vdrv_b = grid(y_row_b - smeta["y_vdrv"])       # 78.840
    y_vdd_t0 = grid(y_row_t + smeta["vdd_b2_ys"][0]) # 130.910
    y_vdd_t1 = grid(y_row_t + smeta["vdd_b2_ys"][1]) # 149.310
    y_vdd_b0 = grid(y_row_b - smeta["vdd_b2_ys"][0]) # 62.690
    y_vdd_b1 = grid(y_row_b - smeta["vdd_b2_ys"][1]) # 44.290
    y_vss_pt = grid(y_row_t + smeta["y_vss_pwr"])    # 109.610
    y_vss_pb = grid(y_row_b - smeta["y_vss_pwr"])    # 83.990

    # A. VDRV: West M5+M4 spine at x_vdrv_sp=1.500 (y_vdrv_b -> flat y_north_edge!) + M4 crossings under VDD M5 + slice M5 straps
    c.rect("metal5", grid(x_vdrv_sp - 1.100), grid(y_vdrv_b - 1.100), grid(x_vdrv_sp + 1.100), y_north_edge)
    c.rect("metal4", grid(x_vdrv_sp - 1.000), grid(y_vdrv_b - 1.000), grid(x_vdrv_sp + 1.000), grid(y_vdrv_t + 1.000))
    c.wire("metal4", [(x_vdrv_sp, y_vdrv_b), (x_arr_l, y_vdrv_b)], 1.600)
    c.wire("metal4", [(x_vdrv_sp, y_vdrv_t), (x_arr_l, y_vdrv_t)], 1.600)
    for yv in (y_vdrv_b, y_vdrv_t):
        via4_array(c, x_vdrv_sp, yv, nx=1, ny=1)
    for y_vs, row_cxs in ((y_vdrv_t, top_cxs), (y_vdrv_b, bot_cxs)):
        c.wire("metal5", [(row_cxs[0], y_vs), (row_cxs[-1], y_vs)], 2.200)
        for sidx in (0, 3, 7, 11, 14):
            via4_array(c, row_cxs[sidx], y_vs, nx=1, ny=1)

    # B. VDD: West M5 spine x_vdd_sp=5.400 (y_r0_vdd -> flat y_north_edge!) + East M5 spine x_vdd_m5_e=270.600
    #    (-0.5 -> flat y_north_edge!), bridged cleanly on M4 under East VSS M5 at M4-empty y_vdd_b0 & y_vdd_t0!
    c.rect("metal5", grid(x_vdd_sp - 1.100), grid(y_r0_vdd - 1.100), grid(x_vdd_sp + 1.100), y_north_edge)
    c.rect("metal5", grid(x_vdd_m5_e - 1.200), -0.500, grid(x_vdd_m5_e + 1.200), y_north_edge)
    for y_vr in (y_vdd_b1, y_vdd_b0, y_vdd_t0, y_vdd_t1):
        # Stop horizontal slice VDD M5 cleanly at x_vdd_e (16 um West of x_vss_m5_e -> ZERO M5 crossing!)
        c.wire("metal5", [(x_vdd_sp, y_vr), (x_vdd_e, y_vr)], 2.200)
        c.wire("metal3", [(x_vdd_sp, y_vr), (x_arr_l, y_vr)], 0.720)
        via3_array(c, x_vdd_sp, y_vr, nx=2, ny=1)
        via4_array(c, x_vdd_sp, y_vr, nx=1, ny=1)
        c.wire("metal3", [(x_arr_r, y_vr), (x_vdd_e, y_vr)], 0.720)
    c.wire("metal3", [(x_vdd_e, y_vdd_b1), (x_vdd_e, y_vdd_t1)], 1.200)
    # Bridge East VDD (x_vdd_e -> x_vdd_m5_e) strictly on M4 at y_vdd_b0 & y_vdd_t0 (100% M4-empty corridor!)
    for y_br in (y_vdd_b0, y_vdd_t0):
        via3_array(c, x_vdd_e, y_br, nx=2, ny=2)
        via4_array(c, x_vdd_e, y_br, nx=1, ny=1)
        c.wire("metal4", [(x_vdd_e, y_br), (x_vdd_m5_e, y_br)], 2.000)
        via4_array(c, x_vdd_m5_e, y_br, nx=1, ny=1)
    # CMOS VDD East M2 trunk + horizontal M5 straps over y_r0_vdd & y_r2_vdd (1.60 um wide -> lower M3-to-M5 cap!)
    c.wire("metal2", [(x_vdd_e, y_r0_vdd), (x_vdd_e, y_vdd_b1)], 1.400)
    for vx_off in (-0.300, +0.300):
        via2_clean(c, grid(x_vdd_e + vx_off), y_vdd_b1)
    cmos_pillar_xs = (44.000, 84.000, 158.000, 222.000)
    for y_rv in (y_r0_vdd, y_r2_vdd):
        c.wire("metal2", [(x_cmos_r, y_rv), (x_vdd_e, y_rv)], 1.000)
        c.wire("metal5", [(x_vdd_sp, y_rv), (x_arr_r, y_rv)], 1.600)
        via4_array(c, x_vdd_sp, y_rv, nx=1, ny=1)
        via3_array(c, x_vdd_sp, y_rv, nx=2, ny=1)
        via2_clean(c, x_vdd_sp, y_rv)
        c.wire("metal2", [(x_vdd_sp, y_rv), (x_cmos_l, y_rv)], 0.900)
        for xs in cmos_pillar_xs:
            via4_array(c, xs, y_rv, nx=1, ny=1)
            via3_array(c, xs, y_rv, nx=2, ny=1)
            for dxv in (-0.300, +0.300):
                via2_clean(c, grid(xs + dxv), y_rv)

    # C. VSS: Bottom M5 bus y=0.500 (0..x_vss_m5_e) + East M5 spine x_vss_m5_e=266.200 (0.50 -> flat y_north_edge!)
    x_m5_vss_l = 9.400  # left edge 8.60 -> 2.10 um East of x_vdd_sp M5 right edge (6.50) >> 1.60 um met5.2!
    c.rect("metal5", x_west_edge, grid(y_vss_m5_bot - 1.100), grid(x_vss_m5_e + 1.200), grid(y_vss_m5_bot + 1.100))
    c.rect("metal5", grid(x_vss_m5_e - 1.200), grid(y_vss_m5_bot - 1.100), grid(x_vss_m5_e + 1.200), y_north_edge)
    # Row 0 VSS pillars down to bottom M5 VSS bus (44.0 is strictly East of b0..b270 [12..39] -> uniform b0..270 cap!)
    r0_vss_pillars = (44.000, 84.000, 138.000)
    for xs in r0_vss_pillars:
        c.wire("metal3", [(xs, y_vss_m5_bot), (xs, y_r0_vss)], 0.900)
        via2_clean(c, xs, y_r0_vss)
        via3_array(c, xs, y_vss_m5_bot, nx=2, ny=1)
        via4_array(c, xs, y_vss_m5_bot, nx=1, ny=1)
    # Shared Row 1/Row 2 VSS horizontal M5 strap (1.60 um wide -> minimizes M3-to-M5 skew on p0..p3!)
    c.wire("metal5", [(x_m5_vss_l, y_r1_vss), (x_vss_m5_e, y_r1_vss)], 1.600)
    r1_vss_pillars = (12.400,) + cmos_pillar_xs
    for xs in r1_vss_pillars:
        via4_array(c, xs, y_r1_vss, nx=1, ny=1)
        via3_array(c, xs, y_r1_vss, nx=2, ny=1)
        for dxv in (-0.300, +0.300):
            via2_clean(c, grid(xs + dxv), y_r1_vss)
    # Heavy M5 VSS straps along Band-1A power rails (y_vss_pb & y_vss_pt) -> East VSS M5 spine
    for y_vs, row_cxs in ((y_vss_pb, bot_cxs), (y_vss_pt, top_cxs)):
        c.wire("metal5", [(row_cxs[0], y_vs), (x_vss_m5_e, y_vs)], 2.200)
        for sidx in (0, 3, 7, 11, 14):
            cx = row_cxs[sidx]
            via3_array(c, cx, y_vs, nx=2, ny=1)
            via4_array(c, cx, y_vs, nx=1, ny=1)

    # --- 7. Bottom Bank Enables + Split-Row Main (`mp_t/mn_t/mp_b/mn_b`) & FFE (`fp/fn`) Trunks ---
    y_en_b_pin  = grid(y_row_b - smeta["y_en_port"])  # 42.590
    y_en_b_bus  = grid(y_en_b_pin - 0.900)            # 41.690
    y_enp_b_bus = grid(y_en_b_pin - 1.800)            # 40.790 (0.94 um above track 39.850!)
    bot_banks = [
        ("em4", "pm4",  bot_cxs[0:8]),
        ("em1", "pm1",  bot_cxs[8:10]),
        ("ef2", "pfa2", bot_cxs[10:14]),
        ("ef0", "pfa0", bot_cxs[14:15]),
    ]
    bot_en_reserve: list[tuple[float, float, float, str]] = []
    bot_en_m3_reserve: list[tuple[float, float, float, str]] = []
    for en_n, enp_n, cxs in bot_banks:
        en_xs = [grid(cx + smeta["x_en_pin"]) for cx in cxs]
        for ex in en_xs:
            c.wire("metal4", [(ex, y_en_b_bus), (ex, y_en_b_pin)], 0.440)
            via3_pad(c, ex, y_en_b_bus)
            bot_en_reserve.append((ex, y_en_b_bus - 0.550, y_en_b_pin, "__bot_en_pin__"))
        if len(en_xs) > 1:
            c.wire("metal3", [(en_xs[0], y_en_b_bus), (en_xs[-1], y_en_b_bus)], 0.380)
        en_tap_x = grid(en_xs[-1] - 2.400)
        c.wire("metal3", [(en_tap_x, y_en_b_bus), (en_xs[-1], y_en_b_bus)], 0.380)
        bot_en_m3_reserve.append((y_en_b_bus, min(en_xs[0], en_tap_x), max(en_xs[-1], en_tap_x), en_n))
        all_nets.setdefault(en_n, []).append((en_tap_x, y_en_b_bus, "metal3"))

        enp_xs = [grid(cx + smeta["x_enp_pin"]) for cx in cxs]
        for ex in enp_xs:
            c.wire("metal4", [(ex, y_enp_b_bus), (ex, y_en_b_pin)], 0.440)
            via3_pad(c, ex, y_enp_b_bus)
            bot_en_reserve.append((ex, y_enp_b_bus - 0.550, y_en_b_pin, "__bot_en_pin__"))
        if len(enp_xs) > 1:
            c.wire("metal3", [(enp_xs[0], y_enp_b_bus), (enp_xs[-1], y_enp_b_bus)], 0.380)
        if enp_n == "pfa2":
            enp_tap_x = grid(enp_xs[0] + 2.400)
            c.wire("metal3", [(enp_xs[0], y_enp_b_bus), (enp_tap_x, y_enp_b_bus)], 0.380)
        else:
            enp_tap_x = grid(enp_xs[-1] - 2.400)
            c.wire("metal3", [(enp_tap_x, y_enp_b_bus), (enp_xs[-1], y_enp_b_bus)], 0.380)
        bot_en_m3_reserve.append((y_enp_b_bus, min(enp_xs[0], enp_tap_x), max(enp_xs[-1], enp_tap_x), enp_n))
        all_nets.setdefault(enp_n, []).append((enp_tap_x, y_enp_b_bus, "metal3"))

    # Split-Row Main (`mp_t/mn_t` Top 13, `mp_b/mn_b` Bot 10) — double-spaced >= 1.80 um pitch!
    y_dinp_b = grid(y_row_b - smeta["y_din_p"])  # 43.290
    y_dinn_b = grid(y_row_b - smeta["y_din_n"])  # 41.890
    y_dinp_t = grid(y_row_t + smeta["y_din_p"])  # 150.310
    y_dinn_t = grid(y_row_t + smeta["y_din_n"])  # 151.710

    # Put BOTH long positive legs (mp_t @ 37.15, mp_b @ 35.35) strictly clear of y_r2_vdd M5 (31.8..33.4),
    # and short mn_t (14 um) @ 33.55, mn_b (2.4 um) @ 31.20 -> slashes mp_b/mn_b skew!
    y_mpt_tap, y_mpb_tap = 37.150, 35.350  # 1.80 um pitch, both >= 2.0 um clear of M5 VDD!
    y_mnt_tap, y_mnb_tap = 33.550, 31.200  # 2.35 um pitch across VDD@32.60 shield!
    for xv, ytap, yt, nm in ((x_mpt_v, y_mpt_tap, y_dinp_t, "mp_t"), (x_mnt_v, y_mnt_tap, y_dinn_t, "mn_t")):
        c.wire("metal3", [(xv, yt), (x_arr_l, yt)], 0.300)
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

    # FFE (`fp`, `fn`) — double-spaced >= 3.00 um pitch on East (`fp` @ 29.40, `fn` @ 26.40)!
    y_fp_tap, y_fn_tap = 29.400, 26.400
    y_f_hop = y_top_en_hop               # 41.500
    for xv, yb, yt, ytap, nm in (
        (x_fp_v, y_dinp_b, y_dinp_t, y_fp_tap, "fp"),
        (x_fn_v, y_dinn_b, y_dinn_t, y_fn_tap, "fn"),
    ):
        for y_row_din in (yb, yt):
            via3_pad(c, grid(x_arr_r + 0.500), y_row_din)
            c.wire("metal3", [(x_arr_r, y_row_din), (grid(x_arr_r + 0.500), y_row_din)], 0.520)
            c.wire("metal4", [(grid(x_arr_r + 0.500), y_row_din), (xv, y_row_din)], 0.440)
            via3_pad(c, xv, y_row_din)
        c.wire("metal3", [(xv, y_f_hop), (xv, yt)], 0.400)
        via3_pad(c, xv, y_f_hop)
        c.wire("metal4", [(xv, ytap), (xv, y_f_hop)], 0.440)
        all_nets.setdefault(nm, []).append((xv, ytap, "metal4"))

    # --- 8. Over-the-Cell M3 Track Grid & Signal-Integrity Guard Reservations ---
    # Every adjacent pair of tracks >= 0.900 um apart, >= 0.95 um clear of VDD/VSS pillar M3 pads,
    # AND leaves ye = 8.90 (above Row 0 y=8.0 pins) 100% open over ct for zero-blockage M3 pin escapes!
    m3_tracks = [
        # Sub-band 0 (below Row 0 pins y=6.0..8.0)
        -0.300, 0.600, 1.500, 2.400, 3.300, 4.200, 5.100,
        # Row 0 pin band
        6.000, 6.900, 7.800,
        # Sub-band 1 (starts at 9.80 -> leaves 8.90 open for Row 0 pin escapes! 10.70, 11.25? -> 9.80, 10.70, 13.20, 14.10, 15.00)
        9.800, 10.700, 13.200, 14.100, 15.000,
        # Row 1 pin band (17.30 left open as Row 1 pin escape!)
        16.400, 17.300, 18.200,
        # Sub-band 2 (over Row 1 NMOS + shared VSS@22.4 + Row 2 NMOS -> double-spaced p0..p3!)
        19.350, 20.250, 21.150, 23.450, 24.350, 25.250,
        # Row 2 pin band (open East of mm: x > 192 -> double-spaced fp/fn!)
        26.400, 27.300, 28.200,
        # Sub-band 3 (over Row 2 PMOS + Row 2 VDD@32.6 + Ch2-Arr -> double-spaced mp/mn + bot/top en!)
        29.400, 30.300, 31.200, 33.550, 34.450, 35.350, 36.250, 37.150, 38.050, 38.950, 39.850,
    ]
    # Prefer over-the-cell PMOS/NMOS bands, channels, pin-free Row1 center (17.30), and East-open Row2 (26.40/28.20)
    pin_band_ys = {6.000, 6.900, 7.800, 16.400, 18.200, 27.300}
    pref_tracks = {yt for yt in m3_tracks if yt not in pin_band_ys}
    router = ManhattanRouter(m3_tracks, m4_min_pitch=0.960, preferred_tracks=pref_tracks)

    # South perimeter ports (phi0..270 West, db0..3 Center-West, d0..3 Center-East under mf -> 0 M4 wall in mm/ct!)
    y_south_port = -0.500
    south_port_xs = {
        "phi0":   14.500,
        "phi90":  18.500,
        "phi180": 22.500,
        "phi270": 26.500,
        "db0":    94.500,
        "db1":    100.500,
        "db2":    106.500,
        "db3":    112.500,
        "d0":     198.500,
        "d1":     204.500,
        "d2":     210.500,
        "d3":     216.500,
    }
    south_ports: dict[str, tuple[float, float]] = {}
    for pnm, px in south_port_xs.items():
        px = grid(px)
        south_ports[pnm] = (px, y_south_port)
        all_nets.setdefault(pnm, []).append((px, y_south_port, "metal4"))

    # Export `sw1` cleanly to flush North-West seam (`(x_sw1_w, y_north_edge)` on M3) via pin-free Row1 center 17.30!
    y_sw1_track = 17.300
    c.rect("metal3", x_west_edge, grid(y_sw1_track - 0.190), grid(x_sw1_w + 0.190), grid(y_sw1_track + 0.190))
    c.rect("metal3", grid(x_sw1_w - 0.190), grid(y_sw1_track - 0.190), grid(x_sw1_w + 0.190), y_north_edge)
    all_nets.setdefault("sw1", []).append((x_sw1_w, y_sw1_track, "metal3"))

    # Exact monotonic East control tracks (>= 1.80 um pitch, m3/m2/m1 >= 9.80 clear of 8.90 escape lane!):
    east_ctrl_order = ["f2", "f1", "f0", "m4", "m3", "m2", "m1", "ffe_en", "tx_ei", "m0"]
    y_east_tracks = [
        -0.300,  # f2     (DOWN from y=6.0, pitch 1.80)
         1.500,  # f1     (DOWN from y=6.0, pitch 1.80)
         3.300,  # f0     (DOWN from y=6.0, pitch 1.80)
         5.100,  # m4     (DOWN from y=6.0, pitch 4.70)
         9.800,  # m3     (pitch 3.40 — leaves 8.90 escape lane open & 10.70 for p_en!)
        13.200,  # m2     (pitch 1.80 — leaves 14.10 for d0!)
        15.000,  # m1     (pitch 4.35)
        19.350,  # ffe_en (East of p0 end x=205 -> 235..273, pitch 1.80)
        21.150,  # tx_ei  (East of p1 end x=201 -> 243..273, pitch 7.05)
        28.200,  # m0     (192..273, completely East of mm!)
    ]
    east_ctrl_ports: dict[str, tuple[float, float]] = {}
    pref_y_map: dict[str, float] = {
        # High-speed double-spaced tracks (>= 1.80 um pitch!), phase-balanced against M5 power rail proximity:
        # Longer p2/p3 on outer tracks (19.35, 25.25), shorter p0/p1 on inner tracks (21.15, 23.45) -> <1.5 fF 4-phase spread!
        "p2":   19.350,
        "p0":   21.150,
        "p1":   23.450,
        "p3":   25.250,
        "mp_t": y_mpt_tap,   # 37.150
        "mp_b": y_mpb_tap,   # 35.350
        "mn_t": y_mnt_tap,   # 33.550
        "mn_b": y_mnb_tap,   # 31.200
        "fp":   y_fp_tap,    # 29.400
        "fn":   y_fn_tap,    # 26.400
        "sw1":  y_sw1_track, # 17.300
    }
    for idx, cnm in enumerate(east_ctrl_order):
        yp = y_east_tracks[idx]
        east_ctrl_ports[cnm] = (x_pad_out, yp)
        all_nets.setdefault(cnm, []).append((x_pad_out, yp, "metal3"))
        pref_y_map[cnm] = yp
    for nm, yt in top_en_taps_y.items():
        pref_y_map[nm] = yt
    for nm in ("phi0", "phi90", "phi180", "phi270"):
        pref_y_map[nm] = -0.300
    # Reverse b0..b270 vs y_r0_vss=2.00 M2/M5 proximity -> uniform 4-phase b0..b270 cap (~8.9 +/- 0.4 fF)!
    for idx_b, nm in enumerate(("b180", "b270", "b0", "b90")):
        pref_y_map[nm] = (2.400, 3.300, 4.200, 5.100)[idx_b]
    # Balance c0..c270 wirelength (c0=50um, c90=43um vs c180=23um, c270=29um) via y_r0_vdd=12.20 M5 proximity + M3 width!
    pref_y_map["c0"]   =  9.800
    pref_y_map["c180"] = 10.700
    pref_y_map["c270"] = 13.200
    pref_y_map["c90"]  = 14.100
    # d0..3 (x: 177..215) sit ABOVE Row 0 (zero M4 walls cutting through ct at x=175..191!),
    # while db0..3 (x: 88..156) sit cleanly in Sub-band 1/3 West!
    for idx_d, nm in enumerate(("db0", "db1", "db2", "db3")):
        pref_y_map[nm] = (10.700, 14.100, 30.300, 33.550)[idx_d]
    for idx_d, nm in enumerate(("d0", "d1", "d2", "d3")):
        pref_y_map[nm] = (14.100, 30.300, 33.550, 36.250)[idx_d]
    pref_y_map["p_en"] = 10.700
    pref_y_map["act_en"] = 2.400
    pref_y_map["ffe_act"] = 0.600
    # Pack short bot_en nets cleanly into unused West halves of East tracks (0 extra height!):
    pref_y_map["pfa2"] = 2.400    # [141..182] shares cleanly with act_en [211..243] (29 um gap!)
    pref_y_map["pm1"]  = 38.950   # [161..185] shares cleanly with pfa1 [209..256] (24 um gap!)
    pref_y_map["pm4"]  = 29.400   # [130..171] shares cleanly with m0 [192..273] (21 um gap!)
    pref_y_map["ef2"]  = 26.400   # [195..218] strictly East of mm (191) & West of fn (244) -> 0 full tracks used!
    pref_y_map["ef0"]  = 21.150   # [205..234] strictly East of p0 (193) & West of tx_ei (243) -> 0 full tracks used!
    pref_y_map["pfa0"] = 4.200    # [151..240] clean dedicated Sub-band 0 track!
    pref_y_map["em4"]  = 39.850   # [11..155] shares cleanly with ef1 [209..256] -> leaves 38.05 open above mp_t(37.15)!
    pref_y_map["em1"]  = 36.250

    # Reserve exact guard tracks between double-spaced high-speed nets so NO aggressor wire ever sneaks in!
    # 1) Coplanar grounded M3 comb shield around p2(19.35), p0(21.15), p1(23.45), p3(25.25):
    router.reserve_m3_span(18.200, 50.0, 127.0, "__hs_guard_p__")
    router.reserve_m3_span(20.250, 50.0, 208.0, "__hs_guard_p__")
    router.reserve_m3_span(24.350, 50.0, 208.0, "__hs_guard_p__")
    for y_sh_tie in (19.350, 21.150, 23.450):
        router.reserve_m3_span(y_sh_tie, 50.0, 54.0, "__hs_guard_p__")
    # 2) Double-sided guard around mp_t(37.15), mp_b(35.35), mn_t(33.55) across West span x in [6..118]:
    router.reserve_m3_span(38.050, 6.0, 118.0, "__hs_guard_m__")
    router.reserve_m3_span(36.250, 6.0, 118.0, "__hs_guard_m__")
    router.reserve_m3_span(34.450, 6.0, 118.0, "__hs_guard_m__")
    # 3) Between fp(29.40) and fn(26.40) across East span x in [175..256]:
    router.reserve_m3_span(27.300, 175.0, 256.0, "__hs_guard_f__")

    # Reserve CMOS power pillars (M4 +-1.65 um via _m4_clear margin, M3 +-0.85 um — leaves ALL chosen tracks open!)
    for y_rv, pxs in ((y_r0_vdd, cmos_pillar_xs), (y_r1_vss, r1_vss_pillars), (y_r2_vdd, cmos_pillar_xs)):
        for xp in pxs:
            for yt in m3_tracks:
                if abs(yt - y_rv) <= 0.850:
                    router.reserve_m3_span(yt, grid(xp - 1.200), grid(xp + 1.200), "__cmos_pwr__")
            for dx_r in (-0.800, 0.000, +0.800):
                router.reserve_m4_seg(grid(xp + dx_r), grid(y_rv - 0.800), grid(y_rv + 0.800), "__cmos_pwr__")
    # Row 0 VSS vertical M3 stubs (y=0.50..2.00) & via4 pads at y=0.50
    for xp in r0_vss_pillars:
        for yt in m3_tracks:
            if yt <= y_r0_vss + 0.850:
                router.reserve_m3_span(yt, grid(xp - 1.200), grid(xp + 1.200), "__r0_vss_p__")
        for dx_r in (-0.800, 0.000, +0.800):
            router.reserve_m4_seg(grid(xp + dx_r), -0.600, grid(y_vss_m5_bot + 0.800), "__r0_vss_p__")
    # West VSS M3 stub at x_pwr_l (y=0.50..2.00 only!) & its bottom via4 pad
    for yt in m3_tracks:
        if yt <= y_r0_vss + 0.850:
            router.reserve_m3_span(yt, grid(x_pwr_l - 1.200), grid(x_pwr_l + 1.200), "__vss_l__")
    for dx_r in (-0.800, 0.000, +0.800):
        router.reserve_m4_seg(grid(x_pwr_l + dx_r), -0.600, grid(y_vss_m5_bot + 0.800), "__vss_l__")
    # West sw1 M3 stem at x_sw1_w (from y_sw1_track upward)
    for yt in m3_tracks:
        if yt >= y_sw1_track - 0.850:
            router.reserve_m3_pad(x_sw1_w, yt, "sw1")
    # Reserve East/West vertical M4 trunks
    router.reserve_m4_seg(x_fp_v, y_fp_tap, y_f_hop, "fp")
    router.reserve_m4_seg(x_fn_v, y_fn_tap, y_f_hop, "fn")
    router.reserve_m4_seg(x_mpt_v, y_mpt_tap, y_dinp_t, "mp_t")
    router.reserve_m4_seg(x_mnt_v, y_mnt_tap, y_dinn_t, "mn_t")
    router.reserve_m4_seg(x_mpb_v, y_mpb_tap, y_dinp_b, "mp_b")
    router.reserve_m4_seg(x_mnb_v, y_mnb_tap, y_dinn_b, "mn_b")
    for rx, ry1, ry2, rnm in bot_en_reserve:
        router.reserve_m4_seg(rx, ry1, ry2, rnm)
    for ry, rx1, rx2, rnm in bot_en_m3_reserve:
        router.reserve_m3_span(ry, rx1, rx2, rnm)
    for nm in top_en_names:
        router.reserve_m4_seg(top_en_xs[nm], top_en_taps_y[nm], y_top_en_hop, nm)
    router.pre_register_nets(all_nets)

    hs_prio = {
        "phi0", "phi90", "phi180", "phi270",
        "b0", "b90", "b180", "b270",
        "c0", "c90", "c180", "c270",
        "p0", "p1", "p2", "p3",
        "mp_t", "mn_t", "mp_b", "mn_b", "fp", "fn",
        "sw1",
    }
    data_prio = {"d0", "d1", "d2", "d3", "db0", "db1", "db2", "db3"}
    east_set = set(east_ctrl_order)
    fanout_ctrl = {"p_en", "act_en", "ffe_act"}
    top_en_set = set(top_en_names)
    net_order = sorted(
        all_nets.items(),
        key=lambda kv: (
            0 if kv[0] in hs_prio else (
                1 if kv[0] in data_prio else (
                    2 if kv[0] in east_set else (
                        3 if kv[0] in fanout_ctrl else (
                            4 if kv[0] in top_en_set else (
                                5 if kv[0] in ("ef2", "em4", "pm4", "em1", "pm1", "pfa2", "pfa0") else (
                                    6 if any(p[2] == "metal4" for p in kv[1]) else 7
                                )
                            )
                        )
                    )
                )
            ),
            max(p[0] for p in kv[1]) - min(p[0] for p in kv[1]),
        ),
    )
    # Rev-E empirically calibrated 4-phase clock/pulse widths (NO M3 comb shield; >=1.35 um empty guard gap!):
    # - Compensates d0/db0 (10.6 fF) vs d3/db3 (14.8/16.8 fF) & c180 (13.4 fF) skew measured across Rev-A/Rev-D:
    #   heavier p0 (0.56) & p2 (0.44) + fastest p1/p3 (0.30) & c270 (0.30) aligns all 4 phases at SF -40C & TT!
    m3_w_map = {
        "c0":   0.380,
        "c90":  0.300,
        "c180": 0.680,
        "c270": 0.300,
        "p0":   0.560,
        "p1":   0.300,
        "p2":   0.440,
        "p3":   0.300,
    }
    assigned_tracks: dict[str, float] = {}
    for net_name, plist in net_order:
        assigned_tracks[net_name] = router.route_net(
            c, net_name, plist, pref_y=pref_y_map.get(net_name), m3_width=m3_w_map.get(net_name, 0.360)
        )

    port_locs = {
        **{k: ("metal4", *south_ports[k]) for k in ("d0", "d1", "d2", "d3", "db0", "db1", "db2", "db3", "phi0", "phi90", "phi180", "phi270")},
        **{k: ("metal3", *east_ctrl_ports[k]) for k in east_ctrl_order},
        "sw1":   ("metal3", x_sw1_w,     y_north_edge),
        "pad_p": ("metal4", x_pad_out,   y_padp_t),
        "pad_n": ("metal4", x_pad_out,   y_seam),
        "vdrv":  ("metal5", x_vdrv_sp,   y_north_edge),
        "vdd":   ("metal5", x_vdd_sp,    y_north_edge),
        "vss":   ("metal5", x_west_edge, y_vss_m5_bot),
    }

    if add_ports:
        order = [
            "d0", "d1", "d2", "d3", "db0", "db1", "db2", "db3",
            "phi0", "phi90", "phi180", "phi270",
            "m0", "m1", "m2", "m3", "m4", "f0", "f1", "f2", "ffe_en",
            "sw1", "tx_ei",
            "pad_p", "pad_n", "vdrv", "vdd", "vss",
        ]
        for pnm in order:
            lyr, px, py = port_locs[pnm]
            c.port(pnm, lyr, px, py)

    return c, {
        "ports": port_locs,
        "south_ports": south_ports,
        "east_ctrl_ports": east_ctrl_ports,
        "x_west_edge": x_west_edge,
        "x_sw1_w": x_sw1_w,
        "x_vdrv_sp": x_vdrv_sp,
        "x_vdd_sp": x_vdd_sp,
        "x_arr_l": x_arr_l,
        "x_arr_r": x_arr_r,
        "x_vdd_e": x_vdd_e,
        "x_vss_m5_e": x_vss_m5_e,
        "x_vdd_m5_e": x_vdd_m5_e,
        "x_pad_out": x_pad_out,
        "y_vss_m5_bot": y_vss_m5_bot,
        "y_r0_vss": y_r0_vss,
        "y_r0_vdd": y_r0_vdd,
        "y_r1_vss": y_r1_vss,
        "y_r2_vdd": y_r2_vdd,
        "y_seam": y_seam,
        "y_vdrv_b": y_vdrv_b,
        "y_vdrv_t": y_vdrv_t,
        "y_vdd_b1": y_vdd_b1,
        "y_vdd_t1": y_vdd_t1,
        "y_vss_pb": y_vss_pb,
        "y_vss_pt": y_vss_pt,
        "y_north_edge": y_north_edge,
        "top_cxs": top_cxs,
        "bot_cxs": bot_cxs,
        "north_power_seam": {
            "y_north_edge": y_north_edge,
            "sw1":       {"layer": "metal3", "x": x_sw1_w,    "y": y_north_edge, "w": 0.380},
            "vdrv_west": {"layer": "metal5", "x": x_vdrv_sp,  "y": y_north_edge, "w": 2.200},
            "vdd_west":  {"layer": "metal5", "x": x_vdd_sp,   "y": y_north_edge, "w": 2.200},
            "vss_east":  {"layer": "metal5", "x": x_vss_m5_e, "y": y_north_edge, "w": 2.400},
            "vdd_east":  {"layer": "metal5", "x": x_vdd_m5_e, "y": y_north_edge, "w": 2.400},
        },
        "assigned_hs_tracks": {k: assigned_tracks[k] for k in ("p0", "p1", "p2", "p3", "mp_t", "mn_t", "mp_b", "mn_b", "fp", "fn")},
    }


# ---------------------------------------------------------------------------
# 2. Integrated 16:1 Compact TX v6 Core Top (`serdes_tx_sst_top_v6_core_pdk`, 39 ports)
# ---------------------------------------------------------------------------

def build_sst_top_v6_core(cache: PdkCache, add_ports: bool = True) -> tuple[Cell, dict]:
    """Assemble integrated 16:1 5.0 Gb/s Compact TX v6 Core Top (`serdes_tx_sst_top_v6_core_pdk`, 39 ports)."""
    c = Cell()
    drv_cell, drv_meta = build_sst_driver_v6_core(cache, add_ports=False)

    # Align verbatim serializer16_5g (bbox x in [-4.50..251.86]) flush to West x = 0.000!
    dx_ser = 4.500
    north_pin_xs = {k: grid(x - dx_ser) for k, (x, _) in drv_meta["south_ports"].items()}
    ser_cell, ser_meta = v5b.build_sst_serializer16_5g(cache, add_ports=False, north_pin_xs=north_pin_xs)

    # Compressed Gap_ser_R0 (~6.95 um total from ser_north=-4.95 to y_r0_vss=2.00; 4x phi @ 0.85 um pitch!)
    y_ser_north = -4.950
    dy_ser = grid(y_ser_north - ser_meta["y_north_port"])  # -54.450 -> ser bot = -56.310!
    c.include(drv_cell, dx=0.0, dy=0.0)
    c.include(ser_cell, dx=dx_ser, dy=dy_ser)

    # Straight 0-jog vertical M4 stitch from serializer North outputs -> driver South inputs
    for nm, (px, py_drv) in drv_meta["south_ports"].items():
        c.wire("metal4", [(px, y_ser_north), (px, py_drv)], 0.520)

    # Export phi0..phi270 cleanly West to x=0.000 on M3 at 0.850 um pitch (-4.25 .. -1.70)
    x_west_port = drv_meta["x_west_edge"]  # 0.000
    phi_ports: dict[str, tuple[float, float]] = {}
    for idx, nm in enumerate(("phi0", "phi90", "phi180", "phi270")):
        yp = grid(-4.250 + idx * 0.850)
        xp = drv_meta["south_ports"][nm][0]
        via3_pad(c, xp, yp)
        c.rect("metal3", x_west_port, grid(yp - 0.190), grid(xp + 0.220), grid(yp + 0.190))
        phi_ports[nm] = (x_west_port, yp)

    # Stitch VSS (serializer West M5 x=1.20 -> driver bottom M5 bus at y=0.500!)
    x_ser_vss_m5 = grid(dx_ser + ser_meta["x_vss_m5_w"])   # 1.200
    y_ser_vss_hi = grid(dy_ser + ser_meta["vss_ys"][-1])   # -16.450
    y_drv_vss_m5 = drv_meta["y_vss_m5_bot"]                # 0.500
    c.wire("metal5", [(x_ser_vss_m5, y_ser_vss_hi), (x_ser_vss_m5, y_drv_vss_m5)], 2.200)

    # Stitch VDD (serializer East M5 x=255.16 -> driver East M5 spine x=270.60 at y=-3.600, 1.80 um clear of VSS M5!)
    x_ser_vdd_m5 = grid(dx_ser + ser_meta["x_vdd_m5_e"])   # 255.160
    y_ser_vdd_hi = grid(dy_ser + ser_meta["vdd_ys"][-1])   # -6.950
    x_drv_vdd_m5_e = drv_meta["x_vdd_m5_e"]                # 270.600
    y_vdd_jog = -3.600
    c.wire("metal5", [
        (x_ser_vdd_m5, y_ser_vdd_hi),
        (x_ser_vdd_m5, y_vdd_jog),
        (x_drv_vdd_m5_e, y_vdd_jog),
        (x_drv_vdd_m5_e, 0.500),
    ], 2.400)

    port_locs: dict[str, tuple[str, float, float]] = {}
    for i in range(16):
        px, py = ser_meta["south_ports"][f"din{i}"]
        port_locs[f"din{i}"] = ("metal4", grid(px + dx_ser), grid(py + dy_ser))
    for nm in ("phi0", "phi90", "phi180", "phi270"):
        port_locs[nm] = ("metal3", *phi_ports[nm])
    for nm in ("rst_n", "clk500_out", "clk250_out"):
        px, py = ser_meta["south_ports"][nm]
        port_locs[nm] = ("metal4", grid(px + dx_ser), grid(py + dy_ser))
    for nm in ("m0", "m1", "m2", "m3", "m4", "f0", "f1", "f2", "ffe_en", "sw1", "tx_ei", "pad_p", "pad_n", "vdrv", "vdd", "vss"):
        port_locs[nm] = drv_meta["ports"][nm]

    if add_ports:
        order = (
            [f"din{i}" for i in range(16)]
            + ["phi0", "phi90", "phi180", "phi270", "rst_n"]
            + ["m0", "m1", "m2", "m3", "m4", "f0", "f1", "f2", "ffe_en"]
            + ["sw1", "tx_ei"]
            + ["pad_p", "pad_n", "vdrv", "clk500_out", "clk250_out", "vdd", "vss"]
        )
        for pnm in order:
            lyr, px, py = port_locs[pnm]
            c.port(pnm, lyr, px, py)

    return c, {
        **drv_meta,
        "ports": port_locs,
        "dy_ser": dy_ser,
        "dx_ser": dx_ser,
        "y_ser_north": y_ser_north,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--only", nargs="*", help="Subset of cells to build & sign off")
    ap.add_argument("--skip-png", action="store_true")
    ap.add_argument("--no-review", action="store_true", help="Only build .mag/.spice and check geometry (fast test)")
    args = ap.parse_args()

    VARIANT_DIR.mkdir(parents=True, exist_ok=True)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    cache = PdkCache(RESULTS_DIR / "_pdk_cache")

    specs = [
        ("serdes_tx_sst_driver_v6_core_pdk", "serdes_tx_sst_driver_5g_v6",
         lambda: build_sst_driver_v6_core(cache, add_ports=True),
         ["pad_p", "pad_n", "vdrv", "vdd", "vss", "phi0", "sw1", "tx_ei"], 420),
        ("serdes_tx_sst_top_v6_core_pdk", "serdes_tx_sst_top_5g_v6",
         lambda: build_sst_top_v6_core(cache, add_ports=True),
         ["pad_p", "pad_n", "vdrv", "vdd", "vss", "phi0", "sw1", "clk500_out", "clk250_out"], 600),
    ]
    if args.only:
        only_set = set(args.only)
        specs = [s for s in specs if s[0] in only_set]

    summary: dict[str, dict] = {}
    for cell_name, src_subckt, builder, rc_watch_nets, timeout_s in specs:
        mag_path = VARIANT_DIR / f"{cell_name}.mag"
        ref_path = VARIANT_DIR / f"{cell_name}_ref.spice"
        review_dir = RESULTS_DIR / "review" / cell_name
        print(f"\n=== Building & Signing Off {cell_name} (from {src_subckt} minus Xldo) ===", flush=True)
        cell, meta = builder()
        bb = cell.bbox()
        print(f"  Raw bbox: x=[{bb[0]:.3f}, {bb[2]:.3f}] (W={bb[2]-bb[0]:.3f}), y=[{bb[1]:.3f}, {bb[3]:.3f}] (H={bb[3]-bb[1]:.3f})", flush=True)
        print(f"  Assigned HS tracks: {meta.get('assigned_hs_tracks')}", flush=True)
        cell.write(mag_path)
        expected_ports = generate_ref_spice_v6_core(src_subckt, cell_name, ref_path)
        if args.no_review:
            continue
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
            "source_subckt": f"{src_subckt} (minus Xldo)",
            "mag": str(mag_path.relative_to(slc.REPO)),
            "ref_spice": str(ref_path.relative_to(slc.REPO)),
            "png": str(png_path.relative_to(slc.REPO)) if not args.skip_png else None,
            "pex_spice": str((review_dir / f"{cell_name}_pex.spice").relative_to(slc.REPO)),
            "rcx_spice": str((review_dir / f"{cell_name}_rcx.spice").relative_to(slc.REPO)),
            "bbox_um": [round(v, 3) for v in bb],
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
            "north_power_seam": meta.get("north_power_seam"),
            "assigned_hs_tracks": meta.get("assigned_hs_tracks"),
            "ports": {k: [v[0], round(v[1], 3), round(v[2], 3)] for k, v in meta["ports"].items()},
        }
        print(
            f"  RESULT {cell_name}: {w_um:.2f}x{h_um:.2f}um ({w_um*h_um:,.1f}um^2) | "
            f"DRC={chk['drc_total']} FP={fp} LVS={lvs_match} prop_err={lvs_prop_err} | "
            f"ports={len(rev['ports'])}/{len(expected_ports)} phys={rev['physical_passed']} rc_ok={summary[cell_name]['rc_devices_preserved']}",
            flush=True,
        )

    if not args.no_review and not args.only:
        out_json = VARIANT_DIR / "tx_core_summary.json"
        out_json.write_text(json.dumps({
            "variant": "v6_r2_core_pdk",
            "pdk": "sky130A",
            "design_intent": DESIGN_INTENT,
            "cells": summary,
        }, indent=2) + "\n")
        print(f"\nWrote {out_json}", flush=True)


if __name__ == "__main__":
    main()
