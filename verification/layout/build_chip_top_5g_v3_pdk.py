#!/usr/bin/env python3
"""Real Physical 5G SerDes v3 Chip-Top Assembler, Multi-Layer Router & Verifier (`serdes_5g_top_v3_pdk`).

Upgrades frozen Plan-C v2 (`v2_roomy`, 936 x 684 um) into isolated full-swing + custom HS I/O v3:
  - Core: `1032 x 684 um = 0.7059 mm^2` (+10.3% = exact +96 um active TX v6 R2 width; core_h = 684 um ZERO growth!)
  - ALL 20 real verified SKY130A PDK macros (14 core + 4 custom 5G HS I/O + 2 local 1.8 V BigFET ESD Clamps):
      * Replaces `tx_sst_v5` (170x257) with R2 replanned unified **`serdes_tx_sst_top_v6_r2_pdk`**
        (`265.8 x 273.4 um` in `R270_MX`: 400/600/800/1000 mVppd full-swing, 2-tap FFE, `tx_ei`,
        distributed 6x1 `28 pF` MIM slim-strip LDO flush against 24 um Central M5 VSS Spine & `vbg`!)
      * Adds 4x **`serdes_5g_hs_io_cell_pdk`** (`181.3 x 78.0 um`, 60x60 oct M5 pad + 2.0 kV dual-diode ESD +
        openEMS 3D EM stacked M5/(M4||M3) bridged T-Coil): mirror-symmetric South TX pair (`R90`/`R90_MX`)
        and 90-deg orthogonal mirror-symmetric East RX pair (`R180`/`MX`), 78 um GSSG pitch!
      * Adds 2x **`serdes_5g_esd_clamp_1v8_pdk`** (`99.0 x 61.5 um`, 1800/0.18 BigFET + 1.63 pF linear MIM,
        M5=0.0%): `esd_clamp_rx` absorbed ZERO-AREA-COST beneath `rx_top_5g` East (`MY`) and `esd_clamp_tx`
        flush beside South TX HS I/O on `VDD_TX / VSS`!
      * Preserves ALL 13 other verified 5G macros (`ldo_kelvin`, guard-ring-fixed `lc_vco_oct`, `bias_top_v2`,
        `lf_5g_prog`, `cp_5g_prog`, `sspd_5g`, `pfd_5g_prog`, `pll_mon_5g`, `clk_host_5g`, `div_ab_5g_v2`,
        `tx_qdiv2_5g`, `rx_top_5g` w/ PI v4, `digital_v4` v4p1), West 50 um NW EM Slit (0 eddy loops),
        61/72 um LC-coil EM keepouts, and exact `x_rx - x_dig = 70.0 um` (0 RX crossings)!
  - 9 Low-ESR v2 Hybrid Decap Banks (`173` tiles = `~205 pF` real TT + `28 pF` inside TX v6 R2 LDO = `~233 pF`),
    including expanded `DEC_TX_E`, `DEC_A_S`, and `DEC_D_E`, plus `76 um`-wide dual-trunk M4/M5 `VDD_TX` feed
    hardened for 38 mA FF+85C full-swing TX peak current!

Strictly isolated under `results/layout/chip_top_5g_20261129/plan_v3_fullswing_io/`.
NEVER modifies frozen `v2_roomy`, `v2_compact`, `v1.0`, or `build_chip_top_5g_pdk.py`!
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
import shutil
import sys
import time

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
for p in (HERE, REPO / "analog/tx/sst/layout"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import build_chip_top_pdk as b4g  # noqa: E402
import build_chip_top_5g_pdk as b5g  # noqa: E402
from build_chip_top_5g_pdk import (  # noqa: E402
    CAP_V2_TT_PF,
    SCALE,
    DecapBank,
    MacroMeta,
    _choose_damped_mask,
    add_box,
    add_layer_hop,
    add_via_12_array,
    add_via_23_array,
    add_via_34_array,
    count_1d_crossings,
    parse_def_bbox_and_ports,
    parse_mag_bbox_and_ports,
    prepare_digital_proxy_v4,
    route_poly,
    u,
)
import decap_5g_tiles_v2 as d2  # noqa: E402
import magicutil as mu  # noqa: E402
from sst_layout_common import grid  # noqa: E402

DX_EAST = 96.0  # Exact +96.0 um East shift absorbing TX v6 R2 (+96.2 um wider than TX v5) with 0 wasted width!


def build_5g_v3_floorplan_spec(
    digital_variant: str = "v4p1",
) -> tuple[float, float, list[MacroMeta], list[DecapBank]]:
    """Construct exact zero-overlap 20-macro 5G v3 (`v3_fullswing_io`) floorplan spec."""
    if digital_variant != "v4p1":
        raise ValueError(f"Unsupported digital_variant={digital_variant!r}; expected 'v4p1'.")

    dig_dir = "digital/pnr/variants/hd_pnr_v4p1_5g_coopt/serdes_digital_top_v4"
    dig_def = REPO / dig_dir / "serdes_digital_top_v4.def"
    dig_gds_rel = f"{dig_dir}/serdes_digital_top_v4.gds"
    dig_def_rel = f"{dig_dir}/serdes_digital_top_v4.def"
    dig_bb, dig_ports = parse_def_bbox_and_ports(dig_def)
    dig_w = dig_bb[2] - dig_bb[0]

    def mk(inst, cell_name, mag_rel, x, y, orient, domain, group, color, extra_mags=None):
        bb, pts = parse_mag_bbox_and_ports(REPO / mag_rel)
        return MacroMeta(
            inst=inst, cell_name=cell_name, mag_rel=mag_rel, extra_mags=extra_mags or [],
            bbox_orig=bb, ports_raw=pts, x=x, y=y, orient=orient,
            domain=domain, group=group, color=color,
        )

    # Exact East-bay alignment (`x_rx - x_dig = 70.0 um` -> 0 RX crossings!)
    x_dig = 544.0 + DX_EAST   # 640.0
    x_rx = 614.0 + DX_EAST    # 710.0
    y_dig = 290.0
    core_w = round(max(936.0 + DX_EAST, x_dig + dig_w + 6.0), 1)  # 1032.0
    core_h = 684.0
    y_vco = 224.0
    y_lf = 108.0
    y_cp = 118.0
    y_sspd = 168.0
    y_ldo = core_h - 124.0    # 560.0

    io_rel = "analog/io/hs_5g/layout/variants/hs_io_5g_pdk/serdes_5g_hs_io_cell_pdk.mag"
    cl_rel = "analog/io/hs_5g/layout/variants/hs_io_5g_pdk/serdes_5g_esd_clamp_1v8_pdk.mag"

    macros: list[MacroMeta] = [
        # --- 1. WEST QUIET ANALOG ISLAND (x = 0 .. 372.5, 100% VERBATIM FROM v2_roomy!) ---
        mk("ldo_kelvin", "serdes_pll_supply_hv18_v2_cur_pdk",
           "analog/ldo/layout/variants/v2_cur_kelvin_pdk/serdes_pll_supply_hv18_v2_cur_pdk.mag",
           0.0, y_ldo, "R0", "vdd_hv33", "LDO", "#fed9a6"),
        mk("lc_vco_oct", "vco5g_lc_div2_oct_pdk",
           "analog/pll/vco_5g/layout/variants/lc_vco_5g_oct_pdk/vco5g_lc_div2_oct_pdk.mag",
           0.0, y_vco, "R90", "vdd_q", "LC-VCO (R90)", "#fbb4ae",
           extra_mags=[
               "analog/pll/vco_5g/layout/variants/lc_vco_5g_oct_pdk/vco5g_lc_active_div2_oct_pdk.mag",
               "analog/pll/vco_5g/layout/variants/ind_oct_2n5_pdk/vco5g_ind_oct_2n5_pdk.mag",
           ]),
        mk("bias_top_v2", "serdes_bias_top_v2_pdk",
           "analog/bias/layout/variants/v2_pdk/serdes_bias_top_v2_pdk.mag",
           0.0, 0.0, "MX", "vdd_bias", "BIAS", "#e5d8bd"),
        mk("lf_5g_prog", "lf_5g_prog_pdk",
           "analog/pll/loop_filter/layout/variants/prog_5g_pdk/lf_5g_prog_pdk.mag",
           196.0, y_lf, "R0", "vdd_q", "PLL v2", "#ccebc5"),
        mk("cp_5g_prog", "cp_5g_prog_pdk",
           "analog/pll/cp/layout/variants/v5_prog_pdk/cp_5g_prog_pdk.mag",
           298.0, y_cp, "MX", "vdd_q", "PLL v2", "#ccebc5"),
        mk("sspd_5g", "sspd_5g_pdk",
           "analog/pll/sspd/layout/variants/sspd_5g_pdk/sspd_5g_pdk.mag",
           306.0, y_sspd, "MX", "vdd_q", "SSPD 5G", "#a6dba0"),

        # --- 2. CENTRAL CLOCK & PLL-DIG/MON BAY (x = 408 .. 535, ZERO CML DISRUPTION!) ---
        mk("pfd_5g_prog", "pfd_5g_prog_pdk",
           "analog/pll/pfd/layout/variants/prog_5g_pdk/pfd_5g_prog_pdk.mag",
           442.0, 386.0, "MX", "vdd_a", "PLL (VDD_A)", "#d4b9da"),
        mk("pll_mon_5g", "pll_mon_5g_pdk",
           "analog/common/monitor/layout/variants/pll_mon_5g_pdk/pll_mon_5g_pdk.mag",
           410.0, 554.0, "MX", "vdd_a", "PLL MON v2", "#d4b9da"),
        mk("clk_host_5g", "serdes_5g_cml_clock_host",
           "results/layout/decap_release_20261125_fvy2da/clock_host_5g/serdes_5g_cml_clock_host.mag",
           408.0, 310.0, "R0", "vdd_a", "CLK 5G", "#decbe4",
           extra_mags=[
               "results/layout/decap_release_20261125_fvy2da/clock_host_5g/serdes_bias_cml_v2_pdk.mag",
               "results/layout/decap_release_20261125_fvy2da/clock_host_5g/serdes_cml_to_cmos_r5_pdk.mag",
           ]),
        mk("div_ab_5g_v2", "pll_div_ab_5g_v2_pdk",
           "analog/pll/divider/layout/variants/div_ab_5g_v2_pdk/pll_div_ab_5g_v2_pdk.mag",
           408.0, 386.0, "R90", "vdd_a", "CLK 5G", "#decbe4"),
        mk("tx_qdiv2_5g", "serdes_rx_qdiv2_8ph_5g_pdk",
           "analog/rx/cmos_rx/layout/variants/v5g_pdk/serdes_rx_qdiv2_8ph_5g_pdk.mag",
           514.0, 289.0, "R90", "vdd_a", "CLK 5G", "#decbe4"),

        # --- 3. NEW FULL-SWING TX v6 R2, RX 5G (w/ PI v4) & DIGITAL v4p1 ---
        mk("tx_sst_v6_r2", "serdes_tx_sst_top_v6_r2_pdk",
           "analog/tx/sst/layout/variants/v6_r2_pdk/serdes_tx_sst_top_v6_r2_pdk.mag",
           408.0, 0.0, "R270_MX", "vdd_tx", "TX v6 R2 (1Vppd)", "#fff2ae"),
        mk("rx_top_5g", "serdes_rx_cmos_top_5g_pdk",
           "analog/rx/cmos_rx/layout/variants/rx_top_5g_pdk/serdes_rx_cmos_top_5g_pdk.mag",
           x_rx, 62.0, "R0", "vdd_rx", "RX 5G (PI v4)", "#ccece6"),
        MacroMeta(
            inst="digital_v4", cell_name="serdes_digital_top_v4", mag_rel="", extra_mags=[],
            bbox_orig=dig_bb, ports_raw=dig_ports, x=x_dig, y=y_dig, orient="R0",
            domain="vdd_d", group=f"DIG {digital_variant}", color="#b3cde3",
            is_digital=True, gds_rel=dig_gds_rel, def_rel=dig_def_rel,
        ),

        # --- 4. NEW LOCAL 1.8 V ACTIVE RC BigFET ESD CLAMPS (M5 = 0.0%) ---
        # RX clamp absorbed ZERO-AREA-COST beneath rx_top_5g East (MY -> vss North under RX M5 VSS slab, vdd South to VDD_RX!)
        mk("esd_clamp_rx", "serdes_5g_esd_clamp_1v8_pdk", cl_rel,
           922.0, -2.0, "MY", "vdd_rx", "ESD 1.8V RX", "#fddaec"),
        # TX clamp sits right beside South TX HS I/O cells (x=604 leaves 7 um M4/via45 bay East of io_tx_n<=597!)
        mk("esd_clamp_tx", "serdes_5g_esd_clamp_1v8_pdk", cl_rel,
           604.0, -106.0, "R0", "vdd_tx", "ESD 1.8V TX", "#fddaec"),

        # --- 5. NEW 4x CUSTOM 5G HS I/O CELLS (Pad + 2kV Dual-Diode ESD + openEMS M5/(M4||M3) Bridged T-Coil) ---
        # Mirror-symmetric South TX pair (82 um GSSG pitch -> 4.0 um air gap prevents T-Coil M3 abutment at y_local=-37!)
        mk("io_tx_p", "serdes_5g_hs_io_cell_pdk", io_rel,
           437.0, -225.0, "R90", "vdd_tx", "HS I/O TX_P", "#fdae6b"),
        mk("io_tx_n", "serdes_5g_hs_io_cell_pdk", io_rel,
           519.0, -225.0, "R90_MX", "vdd_tx", "HS I/O TX_N", "#fdae6b"),
        # 90-deg orthogonal mirror-symmetric East RX pair (82 um GSSG pitch -> 4.0 um air gap prevents T-Coil M3 abutment!)
        mk("io_rx_n", "serdes_5g_hs_io_cell_pdk", io_rel,
           core_w + 45.0, 24.0, "R180", "vdd_rx", "HS I/O RX_N", "#a1d99b"),
        mk("io_rx_p", "serdes_5g_hs_io_cell_pdk", io_rel,
           core_w + 45.0, 106.0, "MX", "vdd_rx", "HS I/O RX_P", "#a1d99b"),
    ]

    # 9 Low-ESR v2 Hybrid Decap Banks (174 tiles = ~206 pF real TT + 28 pF inside TX v6 R2 LDO = ~234 pF!)
    decaps: list[DecapBank] = [
        DecapBank("DEC_HV33", "vdd_hv33", 322.0, y_ldo,  48.0, 120.0, "hv33_split", target_nx=2,  target_ny=6),
        DecapBank("DEC_BIAS", "vdd_bias",   0.0, 158.0, 142.0,  20.0, "exact",      target_nx=6,  target_ny=1,  target_damped=4),
        DecapBank("DEC_Q",    "vdd_q",    196.0,   4.0, 172.0,  96.0, "exact",      target_nx=8,  target_ny=4,  target_damped=8),
        DecapBank("DEC_A",    "vdd_a",    407.0, 612.0, 124.0,  70.0, "exact",      target_nx=6,  target_ny=4,  target_damped=16),
        DecapBank("DEC_A_S",  "vdd_a",    550.0, 310.0,  66.0,  74.0, "exact",      target_nx=3,  target_ny=4,  target_damped=8),
        DecapBank("DEC_D",    "vdd_d",    440.0, 434.0,  92.0, 114.0, "exact",      target_nx=4,  target_ny=6,  target_damped=16),
        DecapBank("DEC_D_E",  "vdd_d",    550.0, 434.0,  66.0, 198.0, "exact",      target_nx=3,  target_ny=11, target_damped=22),
        DecapBank("DEC_TX_E", "vdd_tx",   675.0,   4.0,  22.0, 170.0, "exact",      target_nx=1,  target_ny=9,  target_damped=6),
        DecapBank("DEC_RX_S", "vdd_rx",   710.0,   1.0, 200.0,  37.0, "exact",      target_nx=9,  target_ny=2,  target_damped=13),
    ]

    # Strict zero-overlap assertion across ALL 20 macros + 9 decap banks!
    all_boxes = [(m.inst, (m.x, m.y, m.x + m.w, m.y + m.h)) for m in macros] + [
        (d.name, (d.x, d.y, d.x + d.w, d.y + d.h)) for d in decaps
    ]
    for i in range(len(all_boxes)):
        for j in range(i + 1, len(all_boxes)):
            a, b = all_boxes[i][1], all_boxes[j][1]
            ox = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
            oy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
            if ox * oy > 1e-4:
                raise AssertionError(
                    f"OVERLAP between {all_boxes[i][0]} {a} and {all_boxes[j][0]} {b}: {ox*oy:.1f} um^2"
                )
    return core_w, core_h, macros, decaps


def audit_top_connectivity_v3(
    rects: dict[str, list[tuple[int, int, int, int]]],
    macros: list[MacroMeta],
    decap_placements: list[dict],
    core_w: float,
    core_h: float,
    expected_nets: list[tuple[str, list[tuple[str, str, str]]]],
) -> dict:
    """Fast (<1s) Union-Find connectivity, 8-domain power isolation, 20-macro power tie & same-layer DRC spacing audit."""
    layers = ("metal1", "metal2", "metal3", "metal4", "metal5")
    nodes: list[tuple[str, float, float, float, float]] = []
    by_lyr: dict[str, list[tuple[int, float, float, float, float]]] = defaultdict(list)
    for lyr in layers:
        for x1i, y1i, x2i, y2i in rects.get(lyr, ()):
            if x2i <= x1i or y2i <= y1i:
                continue
            r = (x1i / SCALE, y1i / SCALE, x2i / SCALE, y2i / SCALE)
            idx = len(nodes)
            nodes.append((lyr, *r))
            by_lyr[lyr].append((idx, *r))

    parent = list(range(len(nodes)))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    def overlaps(a, b, tol: float = 1e-6) -> bool:
        return not (a[2] < b[0] - tol or b[2] < a[0] - tol or a[3] < b[1] - tol or b[3] < a[1] - tol)

    for lyr in layers:
        arr = by_lyr[lyr]
        for i in range(len(arr)):
            ii, x1, y1, x2, y2 = arr[i]
            for j in range(i + 1, len(arr)):
                jj, X1, Y1, X2, Y2 = arr[j]
                if not (x2 < X1 - 1e-6 or X2 < x1 - 1e-6 or y2 < Y1 - 1e-6 or Y2 < y1 - 1e-6):
                    union(ii, jj)

    for vlyr, l1, l2 in (("via1", "metal1", "metal2"), ("via2", "metal2", "metal3"), ("via3", "metal3", "metal4"), ("via4", "metal4", "metal5")):
        for x1i, y1i, x2i, y2i in rects.get(vlyr, ()):
            vr = (x1i / SCALE, y1i / SCALE, x2i / SCALE, y2i / SCALE)
            h1 = [ii for ii, x1, y1, x2, y2 in by_lyr[l1] if overlaps((x1, y1, x2, y2), vr)]
            h2 = [ii for ii, x1, y1, x2, y2 in by_lyr[l2] if overlaps((x1, y1, x2, y2), vr)]
            if h1 and h2:
                for a in h1[1:]:
                    union(h1[0], a)
                for b in h2:
                    union(h1[0], b)

    def hit_pt(px: float, py: float, lyr: str, tol: float = 0.25) -> set[int]:
        return {find(ii) for ii, x1, y1, x2, y2 in by_lyr[lyr] if x1 - tol <= px <= x2 + tol and y1 - tol <= py <= y2 + tol}

    pwr_pts = {
        "VSS":      ("metal5", -14.0, 300.0),
        "vdd_hv33": ("metal5", -33.0, core_h - 110.0),
        "vdd_bias": ("metal5", -33.0, 300.0),
        "vdd_q":    ("metal5", -33.0, 60.0),
        "vdd_a":    ("metal5", 460.0, core_h + 33.0),
        "vdd_d":    ("metal5", 760.0, core_h + 33.0),
        "vdd_rx":   ("metal5", core_w + 33.0, 120.0),
        "vdd_tx":   ("metal5", 520.0, -33.0),
    }
    comp_to_nets: dict[int, list[str]] = defaultdict(list)
    pwr_roots: dict[str, int] = {}
    for pname, (lyr, px, py) in pwr_pts.items():
        hr = hit_pt(px, py, lyr, tol=0.2)
        if len(hr) == 1:
            r = next(iter(hr))
            pwr_roots[pname] = r
            comp_to_nets[r].append(f"PWR:{pname}")

    by = {m.inst: m for m in macros}
    opens: list[str] = []
    for net, pins in expected_nets:
        roots = []
        for inst, port, lyr in pins:
            px, py, _ = by[inst].port_world(port)
            roots.append((f"{inst}.{port}", hit_pt(px, py, lyr)))
        all_r = set().union(*(hr for _, hr in roots))
        if len(all_r) != 1 or any(not hr for _, hr in roots):
            opens.append(f"{net}: {[(lbl, len(hr)) for lbl, hr in roots]}")
        for r in all_r:
            comp_to_nets[r].append(net)

    macro_pwr_fails: list[str] = []
    macro_pwr_map = [
        ("ldo_kelvin", "vin", "metal5", "vdd_hv33"),
        ("ldo_kelvin", "quiet", "metal5", "vdd_q"),
        ("ldo_kelvin", "host", "metal2", "vdd_bias"),
        ("ldo_kelvin", "vss", "metal4", "VSS"),
        ("lc_vco_oct", "vdd", "metal4", "vdd_q"),
        ("lc_vco_oct", "vss", "metal4", "VSS"),
        ("bias_top_v2", "vdd", "metal3", "vdd_bias"),
        ("bias_top_v2", "vss", "metal1", "VSS"),
        ("lf_5g_prog", "vdd", "metal3", "vdd_q"),
        ("lf_5g_prog", "vss", "metal3", "VSS"),
        ("cp_5g_prog", "vdd", "metal3", "vdd_q"),
        ("cp_5g_prog", "vss", "metal3", "VSS"),
        ("sspd_5g", "vdd", "metal3", "vdd_q"),
        ("sspd_5g", "vss", "metal3", "VSS"),
        ("pfd_5g_prog", "vdd", "metal3", "vdd_a"),
        ("pfd_5g_prog", "vss", "metal3", "VSS"),
        ("pll_mon_5g", "vdd", "metal3", "vdd_a"),
        ("pll_mon_5g", "vss", "metal3", "VSS"),
        ("clk_host_5g", "vdd_clk", "metal5", "vdd_a"),
        ("clk_host_5g", "vss", "metal5", "VSS"),
        ("div_ab_5g_v2", "vdd", "metal4", "vdd_a"),
        ("div_ab_5g_v2", "vss", "metal4", "VSS"),
        ("tx_qdiv2_5g", "vdd", "metal3", "vdd_a"),
        ("tx_qdiv2_5g", "vss", "metal3", "VSS"),
        ("tx_sst_v6_r2", "vdd", "metal5", "vdd_tx"),
        ("tx_sst_v6_r2", "vss", "metal5", "VSS"),
        ("rx_top_5g", "vdd", "metal5", "vdd_rx"),
        ("rx_top_5g", "vss", "metal5", "VSS"),
        ("esd_clamp_rx", "vdd", "metal4", "vdd_rx"),
        ("esd_clamp_rx", "vss", "metal4", "VSS"),
        ("esd_clamp_tx", "vdd", "metal4", "vdd_tx"),
        ("esd_clamp_tx", "vss", "metal4", "VSS"),
        ("io_tx_p", "vdd", "metal4", "vdd_tx"),
        ("io_tx_p", "vss", "metal4", "VSS"),
        ("io_tx_n", "vdd", "metal4", "vdd_tx"),
        ("io_tx_n", "vss", "metal4", "VSS"),
        ("io_rx_n", "vdd", "metal4", "vdd_rx"),
        ("io_rx_n", "vss", "metal4", "VSS"),
        ("io_rx_p", "vdd", "metal4", "vdd_rx"),
        ("io_rx_p", "vss", "metal4", "VSS"),
    ]
    for inst, port, lyr, dom in macro_pwr_map:
        px, py, _ = by[inst].port_world(port)
        if inst == "div_ab_5g_v2" and port == "vss":
            py = 545.8
        hr = hit_pt(px, py, lyr)
        exp_r = pwr_roots.get(dom, -999)
        if hr != {exp_r}:
            macro_pwr_fails.append(f"{inst}.{port}->{dom} got={hr} exp={exp_r}")
    dig = by["digital_v4"]
    if hit_pt(dig.x + dig.w - 2.0, dig.y + 33.2, "metal5") != {pwr_roots.get("vdd_d", -999)}:
        macro_pwr_fails.append("digital_v4.VPWR->vdd_d")
    if hit_pt(dig.x + dig.w - 2.0, dig.y + 15.2, "metal5") != {pwr_roots.get("VSS", -999)}:
        macro_pwr_fails.append("digital_v4.VGND->VSS")

    decap_ok = 0
    decap_fails: list[str] = []
    for b in decap_placements:
        rvdd = hit_pt(*b["vdd_pt"], "metal5", tol=0.25)
        rvss = hit_pt(*b["vss_pt"], "metal5", tol=0.25)
        ok_b = (rvdd == {pwr_roots.get(b["domain"], -1)} and rvss == {pwr_roots.get("VSS", -2)})
        if b["name"] == "DEC_HV33":
            rb_vdd = hit_pt(*b["bot_vdd_pt"], "metal5", tol=0.25)
            rb_vss = hit_pt(*b["bot_vss_pt"], "metal5", tol=0.25)
            ok_damp = (
                len(rb_vdd) == 1
                and rb_vdd != {pwr_roots.get("vdd_hv33", -1)}
                and rb_vdd != {pwr_roots.get("VSS", -2)}
                and rb_vss == {pwr_roots.get("VSS", -2)}
            )
            ok_b = ok_b and ok_damp
            if not ok_damp:
                decap_fails.append(f"DEC_HV33_DAMP: bot_vdd={rb_vdd}, bot_vss={rb_vss}")
        if ok_b:
            decap_ok += 1
        else:
            decap_fails.append(
                f"{b['name']}({b['domain']}): vdd={rvdd} vs {pwr_roots.get(b['domain'])}, vss={rvss} vs {pwr_roots.get('VSS')}"
            )

    min_sp = {"metal2": 0.145, "metal3": 0.305, "metal4": 0.305, "metal5": 1.605}
    spacing_viols: list[str] = []
    for lyr, sp in min_sp.items():
        arr = by_lyr[lyr]
        for i in range(len(arr)):
            ii, x1, y1, x2, y2 = arr[i]
            ri = find(ii)
            for j in range(i + 1, len(arr)):
                jj, X1, Y1, X2, Y2 = arr[j]
                if find(jj) == ri:
                    continue
                dx = max(0.0, max(X1 - x2, x1 - X2))
                dy = max(0.0, max(Y1 - y2, y1 - Y2))
                if dx < sp and dy < sp and (dx * dx + dy * dy) < sp * sp - 1e-6:
                    if len(spacing_viols) < 25:
                        spacing_viols.append(f"{lyr} d=({dx:.3f},{dy:.3f})<{sp} @ ({x1:.1f},{y1:.1f})..({X1:.1f},{Y1:.1f})")

    shorts = [ns for ns in comp_to_nets.values() if len(ns) > 1]
    res = {
        "signal_nets_checked": len(expected_nets),
        "opens": opens,
        "shorts": shorts,
        "power_domains_distinct": len(set(pwr_roots.values())),
        "macro_pwr_ties_ok": len(macro_pwr_map) + 2 - len(macro_pwr_fails),
        "macro_pwr_ties_total": len(macro_pwr_map) + 2,
        "macro_pwr_fails": macro_pwr_fails,
        "decap_banks_connected": decap_ok,
        "decap_banks_total": len(decap_placements),
        "decap_fails": decap_fails,
        "top_spacing_viols_count": len(spacing_viols),
        "top_spacing_viols_sample": spacing_viols[:10],
    }
    print(
        f"[top_audit_v3] signals={len(expected_nets)} opens={len(opens)} shorts={len(shorts)} | "
        f"pwr_domains={res['power_domains_distinct']}/8 | macro_pwr={res['macro_pwr_ties_ok']}/{res['macro_pwr_ties_total']} | "
        f"decap_tied={decap_ok}/{len(decap_placements)} | top_spacing_viols={len(spacing_viols)}",
        flush=True,
    )
    for msg in opens[:8] + [f"SHORT:{s}" for s in shorts[:8]] + macro_pwr_fails[:8] + decap_fails[:8] + spacing_viols[:8]:
        print(f"    AUDIT_ISSUE: {msg}", flush=True)
    return res


def build_chip_top_5g_v3(
    work: Path,
    digital_variant: str = "v4p1",
    run_drc: bool = False,
    run_extract: bool = False,
    export_gds: bool = False,
) -> dict:
    t0 = time.time()
    work = work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    core_w, core_h, macros, decaps = build_5g_v3_floorplan_spec(digital_variant=digital_variant)
    m_map = {m.inst: m for m in macros}

    ldo = m_map["ldo_kelvin"]
    vco = m_map["lc_vco_oct"]
    bias = m_map["bias_top_v2"]
    lf = m_map["lf_5g_prog"]
    cp = m_map["cp_5g_prog"]
    sspd = m_map["sspd_5g"]
    pfd = m_map["pfd_5g_prog"]
    mon = m_map["pll_mon_5g"]
    clk = m_map["clk_host_5g"]
    div = m_map["div_ab_5g_v2"]
    tq = m_map["tx_qdiv2_5g"]
    tx = m_map["tx_sst_v6_r2"]
    rx = m_map["rx_top_5g"]
    dig = m_map["digital_v4"]
    cl_rx = m_map["esd_clamp_rx"]
    cl_tx = m_map["esd_clamp_tx"]
    io_tx_p = m_map["io_tx_p"]
    io_tx_n = m_map["io_tx_n"]
    io_rx_n = m_map["io_rx_n"]
    io_rx_p = m_map["io_rx_p"]

    y_vco = vco.y
    y_vss_vco_lo, y_vss_vco_hi = 532.0, 552.0  # 61.0 um N of coil (471)
    y_slit_lo, y_slit_hi = 480.0, 530.0        # 50 um NW slit in West M5 VSS ring
    y_vss_vco_mid = 0.5 * (y_vss_vco_lo + y_vss_vco_hi)
    x_rx = rx.x  # 710.0

    # 1. Stage all real 5G .mag subcells (deduplicating shared HS IO / ESD Clamp cells)
    staged = 0
    seen_mags: set[str] = set()
    for m in macros:
        if m.is_digital:
            prepare_digital_proxy_v4(work, m.gds_rel, m.cell_name)
        else:
            for rel in [m.mag_rel, *m.extra_mags]:
                src = REPO / rel
                assert src.exists(), f"Missing 5G v3 macro mag: {src}"
                if src.name not in seen_mags:
                    shutil.copy2(src, work / src.name)
                    seen_mags.add(src.name)
                    staged += 1
    print(f"[chip_top_5g_v3] Staged {staged} unique SKY130A .mag files + digital proxy ({len(macros)} macro instances)", flush=True)

    decap_dir = work / "decap_tiles"
    decap_sum = d2.stage_5g_decap_v2_tiles(decap_dir)
    assert decap_sum["all_drc_clean"], f"5G decap v2 tile DRC failed: {decap_sum}"
    for key in ("direct_1v8", "damped_1v8", "hv33", "hv33_rdamp15"):
        src_mag = Path(decap_sum["tiles"][key]["mag"])
        shutil.copy2(src_mag, work / src_mag.name)

    # 2. Compose hierarchical `serdes_5g_top_v3_pdk.mag`
    top_name = "serdes_5g_top_v3_pdk"
    rects: dict[str, list[tuple[int, int, int, int]]] = {}
    uses: list[str] = []
    labels: list[tuple[str, int, int, int, int, str, int | None]] = []

    for m in macros:
        tf = m.tf
        bx0, by0, bx1, by1 = [u(v) for v in m.bbox_orig]
        uses.append("\n".join([
            f"use {m.cell_name}  {m.inst}",
            "timestamp 0",
            f"transform {tf[0]} {tf[1]} {tf[2]} {tf[3]} {tf[4]} {tf[5]}",
            f"box {bx0} {by0} {bx1} {by1}",
        ]))

    # 2b. Array 9 Low-ESR v2 Hybrid Decap Banks (`M5=0%`) + `strap_decap_bank_v2` M4/M5 Comb Meshes
    px, py = d2.PITCH_X, d2.PITCH_Y
    box_u = decap_sum["tiles"]["direct_1v8"]["box_um"]
    uw, uh = box_u[2] - box_u[0], box_u[3] - box_u[1]
    ux0, uy0, ux1, uy1 = [u(v) for v in box_u]
    rd_info = decap_sum["tiles"]["hv33_rdamp15"]
    rd_box = rd_info["box_um"]
    rd_ux0, rd_uy0, rd_ux1, rd_uy1 = [u(v) for v in rd_box]

    tile_counts = defaultdict(lambda: {"direct": 0, "damped": 0, "hv33": 0, "hv33_damped": 0, "cap_pf": 0.0})
    decap_placements: list[dict] = []

    for d in decaps:
        if d.damp_mode == "hv33_split":
            nx = 2
            arr_w = (nx - 1) * px + uw
            ox = grid(d.x + 0.5 * (d.w - arr_w) - box_u[0])
            oy_bot = grid(d.y + 1.0)
            oy_rd = grid(d.y + 75.5)
            oy_top = grid(d.y + 85.0)
            tcell_hv = decap_sum["tiles"]["hv33"]["cell"]
            for ix in range(nx):
                for iy in range(4):
                    tile_x, tile_y = grid(ox + ix * px), grid(oy_bot + iy * py)
                    uses.append("\n".join([
                        f"use {tcell_hv}  {d.name}_DAMP_{ix}_{iy}",
                        "timestamp 0",
                        f"transform 1 0 {u(tile_x)} 0 1 {u(tile_y)}",
                        f"box {ux0} {uy0} {ux1} {uy1}",
                    ]))
                for iy in range(2):
                    tile_x, tile_y = grid(ox + ix * px), grid(oy_top + iy * py)
                    uses.append("\n".join([
                        f"use {tcell_hv}  {d.name}_DIR_{ix}_{iy}",
                        "timestamp 0",
                        f"transform 1 0 {u(tile_x)} 0 1 {u(tile_y)}",
                        f"box {ux0} {uy0} {ux1} {uy1}",
                    ]))
            ox_rd = grid(ox + 0.5 * ((nx - 1) * px + d2.TILE_X0 + d2.TILE_X1) - 0.5 * (rd_box[0] + rd_box[2]))
            uses.append("\n".join([
                f"use {rd_info['cell']}  {d.name}_RDAMP15",
                "timestamp 0",
                f"transform 1 0 {u(ox_rd)} 0 1 {u(oy_rd)}",
                f"box {rd_ux0} {rd_uy0} {rd_ux1} {rd_uy1}",
            ]))
            s_bot = d2.strap_decap_bank_v2(rects, ox, oy_bot, nx=2, ny=4, vdd_header_side="north", vss_header_side="south", header_w_um=3.20)
            s_top = d2.strap_decap_bank_v2(rects, ox, oy_top, nx=2, ny=2, vdd_header_side="south", vss_header_side="north", header_w_um=3.20)

            rd_in_x0 = grid(ox_rd + rd_info["ports"]["vdd_in"]["bar_x"][0])
            rd_in_x1 = grid(ox_rd + rd_info["ports"]["vdd_in"]["bar_x"][1])
            rd_in_y0 = grid(oy_rd + rd_info["ports"]["vdd_in"]["bar_y"][0])
            rd_in_y1 = grid(oy_rd + rd_info["ports"]["vdd_in"]["bar_y"][1])
            rd_dn_y0 = grid(oy_rd + rd_info["ports"]["vdd_damp"]["bar_y"][0])
            rd_dn_y1 = grid(oy_rd + rd_info["ports"]["vdd_damp"]["bar_y"][1])

            add_box(rects, "metal4", rd_in_x0, rd_in_y0, rd_in_x1, rd_in_y1 + 1.60)
            add_box(rects, "metal4", rd_in_x0, rd_dn_y0 - 1.60, rd_in_x1, rd_dn_y1)
            top_vdd_b = s_top["vdd_header_m5_box"]
            bot_vdd_b = s_bot["vdd_header_m5_box"]
            y_v4_in = grid(rd_in_y1 + 0.70)
            y_v4_dn = grid(rd_dn_y0 - 0.70)
            add_box(rects, "metal5", top_vdd_b[0], y_v4_in - 1.00, top_vdd_b[2], top_vdd_b[3])
            add_box(rects, "metal5", bot_vdd_b[0], bot_vdd_b[1], bot_vdd_b[2], y_v4_dn + 1.00)
            b4g.add_via_45_array(rects, 0.5 * (top_vdd_b[0] + top_vdd_b[2]), y_v4_in, 8, 1)
            b4g.add_via_45_array(rects, 0.5 * (bot_vdd_b[0] + bot_vdd_b[2]), y_v4_dn, 8, 1)

            cap_pf = 12 * CAP_V2_TT_PF["hv33"]
            tile_counts[d.domain]["hv33"] += 4
            tile_counts[d.domain]["hv33_damped"] += 8
            tile_counts[d.domain]["cap_pf"] = round(tile_counts[d.domain]["cap_pf"] + cap_pf, 2)
            decap_placements.append(dict(
                name=d.name, domain=d.domain, nx=2, ny=6,
                direct=0, damped=0, hv33=4, hv33_damped=8, cap_pf=round(cap_pf, 2),
                x=d.x, y=d.y, w=d.w, h=d.h, ox=ox, oy=oy_bot,
                top_strap=s_top, bot_strap=s_bot, ox_rd=ox_rd, oy_rd=oy_rd,
                vdd_pt=(0.5 * (top_vdd_b[0] + top_vdd_b[2]), 0.5 * (top_vdd_b[1] + top_vdd_b[3])),
                vss_pt=(0.5 * (s_top["vss_header_m5_box"][0] + s_top["vss_header_m5_box"][2]),
                        0.5 * (s_top["vss_header_m5_box"][1] + s_top["vss_header_m5_box"][3])),
                bot_vdd_pt=(0.5 * (bot_vdd_b[0] + bot_vdd_b[2]), 0.5 * (bot_vdd_b[1] + bot_vdd_b[3])),
                bot_vss_pt=(0.5 * (s_bot["vss_header_m5_box"][0] + s_bot["vss_header_m5_box"][2]),
                            0.5 * (s_bot["vss_header_m5_box"][1] + s_bot["vss_header_m5_box"][3])),
            ))
            continue

        nx = d.target_nx or max(1, int((d.w - 2.0 - uw) // px) + 1)
        ny = d.target_ny or max(1, int((d.h - 2.0 - uh) // py) + 1)
        arr_w = (nx - 1) * px + uw
        arr_h = (ny - 1) * py + uh
        ox = grid(d.x + 0.5 * (d.w - arr_w) - box_u[0])
        oy = grid(d.y + 0.5 * (d.h - arr_h) - box_u[1])
        dmp_set = _choose_damped_mask(nx, ny, d.target_damped or 0)

        n_dir = n_dmp = 0
        for ix in range(nx):
            for iy in range(ny):
                tkey = "damped_1v8" if (ix, iy) in dmp_set else "direct_1v8"
                if tkey == "direct_1v8":
                    n_dir += 1
                else:
                    n_dmp += 1
                tcell = decap_sum["tiles"][tkey]["cell"]
                tile_x, tile_y = grid(ox + ix * px), grid(oy + iy * py)
                uses.append("\n".join([
                    f"use {tcell}  {d.name}_{ix}_{iy}",
                    "timestamp 0",
                    f"transform 1 0 {u(tile_x)} 0 1 {u(tile_y)}",
                    f"box {ux0} {uy0} {ux1} {uy1}",
                ]))
        strap = d2.strap_decap_bank_v2(
            rects, ox, oy, nx=nx, ny=ny,
            vdd_header_side="north", vss_header_side="south", header_w_um=3.20,
        )
        cap_pf = n_dir * CAP_V2_TT_PF["direct_1v8"] + n_dmp * CAP_V2_TT_PF["damped_1v8"]
        tile_counts[d.domain]["direct"] += n_dir
        tile_counts[d.domain]["damped"] += n_dmp
        tile_counts[d.domain]["cap_pf"] = round(tile_counts[d.domain]["cap_pf"] + cap_pf, 2)
        vb = strap["vdd_header_m5_box"]
        sb = strap["vss_header_m5_box"]
        decap_placements.append(dict(
            name=d.name, domain=d.domain, nx=nx, ny=ny,
            direct=n_dir, damped=n_dmp, hv33=0, hv33_damped=0, cap_pf=round(cap_pf, 2),
            x=d.x, y=d.y, w=d.w, h=d.h, ox=ox, oy=oy, strap=strap,
            vdd_pt=(0.5 * (vb[0] + vb[2]), 0.5 * (vb[1] + vb[3])),
            vss_pt=(0.5 * (sb[0] + sb[2]), 0.5 * (sb[1] + sb[3])),
        ))
    dp_by = {b["name"]: b for b in decap_placements}

    # 2c. Full-Height Dual P+ Substrate Guard Moat at x = 387.0 & 397.0 (ZERO macro/decap return current!)
    b4g.paint_guard_moat_rects(rects, 386.2, 6.0, 387.8, core_h - 6.0)
    b4g.paint_guard_moat_rects(rects, 396.2, 6.0, 397.8, core_h - 6.0)

    # 2d. EM-Hardened Open-Loop 14-16 um M5 VSS Perimeter Ring (50 um NW slit breaks eddy loop around West coil!)
    add_box(rects, "metal5", -21.0, -23.0, core_w + 23.0, -7.0)                      # South 16 um VSS
    add_box(rects, "metal5", core_w + 7.0, -21.0, core_w + 23.0, core_h + 21.0)      # East 16 um VSS
    add_box(rects, "metal5", -21.0, core_h + 7.0, core_w + 23.0, core_h + 21.0)      # North 14 um VSS
    add_box(rects, "metal5", -21.0, -21.0, -7.0, y_slit_lo)                          # West-South 14 um VSS
    add_box(rects, "metal5", -21.0, y_slit_hi, -7.0, core_h + 21.0)                  # West-North 14 um VSS

    # Full-height 24 um Central M5 VSS Spine (`x=373..397`)
    add_box(rects, "metal5", 373.0, -14.0, 397.0, core_h + 14.0)

    # Kelvin substrate ties at South & North ends of dual P+ moats (0 mA DC!)
    for xm in (387.0, 397.0):
        b4g.add_wire_rect(rects, "metal2", [(xm, 4.0), (xm, 7.0)], 1.60)
        b4g.add_via_234_array(rects, xm, 4.5, 2, 2)
        b4g.add_wire_rect(rects, "metal4", [(xm, -14.0), (xm, 4.5)], 2.40)
        b4g.add_via_45_array(rects, xm, -14.0, 2, 3)
        b4g.add_wire_rect(rects, "metal2", [(xm, core_h - 7.0), (xm, core_h - 4.0)], 1.60)
        b4g.add_via_234_array(rects, xm, core_h - 4.5, 2, 2)
        b4g.add_wire_rect(rects, "metal4", [(xm, core_h - 4.5), (xm, core_h + 14.0)], 2.40)
        b4g.add_via_45_array(rects, xm, core_h + 14.0, 2, 3)

    # 7 separated outer M5 supply rails (>= 5 um outside VSS ring & >= 12 um between domains!)
    # Notice South VDD_TX starts at x=438 (opening x=397..435 M5-free window for ZERO-VIA TX HS IO VSS return!)
    # and ends at x=686 (14 um clear of VDD_RX starting at x=700!)
    b4g.add_wire_rect(rects, "metal5", [(-33.0, 440.0), (-33.0, core_h + 33.0), (376.0, core_h + 33.0)], 12.0)           # 1. VDD_HV33
    b4g.add_wire_rect(rects, "metal5", [(-33.0, 172.0), (-33.0, 420.0)], 8.0)                                              # 2. VDD_BIAS
    b4g.add_wire_rect(rects, "metal5", [(-33.0, 152.0), (-33.0, -33.0), (382.0, -33.0)], 12.0)                             # 3. VDD_Q
    b4g.add_wire_rect(rects, "metal5", [(400.0, core_h + 33.0), (530.0, core_h + 33.0)], 12.0)                             # 4. VDD_A
    b4g.add_wire_rect(rects, "metal5", [(548.0, core_h + 33.0), (core_w + 33.0, core_h + 33.0), (core_w + 33.0, 278.0)], 14.0)  # 5. VDD_D
    b4g.add_wire_rect(rects, "metal5", [(700.0, -33.0), (core_w + 33.0, -33.0), (core_w + 33.0, 258.0)], 14.0)             # 6. VDD_RX
    add_box(rects, "metal5", 438.0, -40.0, 686.0, -26.0)                                                                   # 7. VDD_TX (14 um hardened for 38 mA!)

    # =========================================================================
    # 2e. Tie ALL 20 Macros & ALL 9 Low-ESR v2 Decap Banks to Power & Ground!
    # =========================================================================

    # 1) LDO Kelvin + DEC_HV33 (VERBATIM FROM v2_roomy)
    p = ldo.port_world("vin")
    add_box(rects, "metal5", p[0] - 6.0, p[1] - 2.4, p[0] + 6.0, core_h + 4.6)
    b4g.add_via_45_array(rects, p[0], core_h + 1.2, 6, 3)
    add_box(rects, "metal4", p[0] - 6.0, core_h - 1.4, p[0] + 6.0, core_h + 37.0)
    b4g.add_via_45_array(rects, p[0], core_h + 33.0, 6, 4)

    bhv = dp_by["DEC_HV33"]
    tb_vdd = bhv["top_strap"]["vdd_header_m5_box"]
    tb_vss = bhv["top_strap"]["vss_header_m5_box"]
    bb_vss = bhv["bot_strap"]["vss_header_m5_box"]
    add_box(rects, "metal5", tb_vss[0], tb_vss[1], tb_vss[2], core_h + 14.0)
    add_box(rects, "metal5", bb_vss[0], bb_vss[1], 397.0, bb_vss[3] + 1.0)
    add_box(rects, "metal4", 318.0, tb_vdd[1], tb_vdd[0] + 8.0, tb_vdd[3])
    b4g.add_via_45_array(rects, tb_vdd[0] + 4.0, 0.5 * (tb_vdd[1] + tb_vdd[3]), 4, 2)
    add_box(rects, "metal4", 318.0, tb_vdd[1], 323.0, core_h + 37.0)
    b4g.add_via_45_array(rects, 320.5, core_h + 33.0, 3, 4)

    pq = ldo.port_world("quiet")
    add_box(rects, "metal5", pq[0] - 2.6, pq[1] - 7.0, 323.8, pq[1] + 7.0)
    add_box(rects, "metal5", 314.2, y_vco + 10.0, 323.8, pq[1] + 7.0)
    add_box(rects, "metal5", 314.0, y_vco + 1.5, 338.0, y_vss_vco_lo - 2.2)

    ph = ldo.port_world("host")
    b4g.add_wire_rect(rects, "metal2", [(ph[0], ph[1]), (-4.5, ph[1])], 1.20)
    add_via_23_array(rects, -4.5, ph[1], 2, 2)
    b4g.add_wire_rect(rects, "metal3", [(-4.5, ph[1]), (-4.5, 390.0)], 1.20)
    add_via_34_array(rects, -4.5, 390.0, 2, 2)
    b4g.add_wire_rect(rects, "metal4", [(-4.5, 390.0), (-33.0, 390.0)], 2.00)
    b4g.add_via_45_array(rects, -33.0, 390.0, 2, 2)

    # 2) LC-VCO + LDO VSS (VERBATIM FROM v2_roomy)
    add_box(rects, "metal4", 297.0, y_vco + 1.5, 323.0, y_vco + 9.5)
    add_box(rects, "metal4", 298.05, y_vco + 9.0, 301.95, y_vco + 16.0)
    add_box(rects, "metal5", 297.0, y_vco + 1.5, 338.0, y_vco + 10.0)
    b4g.add_via_45_array(rects, 310.0, y_vco + 5.5, 10, 4)
    b4g.add_via_45_array(rects, 300.0, y_vco + 14.7, 2, 1)
    add_box(rects, "metal5", 298.1, y_vco + 8.0, 301.9, y_vco + 15.7)
    add_via_34_array(rects, 300.0, y_vco + 15.0, 4, 2, pitch=0.80)
    add_box(rects, "metal3", 298.2, y_vco + 4.0, 301.8, y_vco + 15.8)
    add_via_34_array(rects, 300.0, y_vco + 5.5, 4, 3, pitch=0.80)

    add_box(rects, "metal4", 296.0, y_vco + 17.4, 304.0, y_vco + 21.8)
    b4g.add_via_45_array(rects, 300.0, y_vco + 18.5, 4, 1)
    add_box(rects, "metal4", 289.0, y_vco + 20.2, 311.0, y_vco + 21.8)
    b4g.add_via_45_array(rects, 300.0, y_vco + 21.0, 12, 1)
    add_box(rects, "metal5", 286.0, y_vco + 17.5, 311.5, y_vss_vco_hi)
    add_box(rects, "metal4", 301.0, y_vss_vco_lo, 336.0, y_vss_vco_hi)
    b4g.add_via_45_array(rects, 306.0, y_vss_vco_mid, 4, 9)
    b4g.add_via_45_array(rects, 331.0, y_vss_vco_mid, 4, 9)
    add_box(rects, "metal5", 326.0, y_vss_vco_lo, 397.0, y_vss_vco_hi)
    pv = ldo.port_world("vss")
    add_box(rects, "metal4", pv[0] - 2.0, y_vss_vco_mid, pv[0] + 2.0, pv[1] + 1.0)

    # 3) BIAS Top v2 + DEC_BIAS (VERBATIM FROM v2_roomy)
    pbv = bias.port_world("vdd")
    add_box(rects, "metal3", pbv[0] - 0.70, pbv[1] - 0.30, pbv[0] + 0.70, 154.0)
    add_box(rects, "metal3", pbv[0] - 1.60, 153.4, pbv[0] + 1.60, 156.2)
    add_via_34_array(rects, pbv[0], 155.0, 4, 3)
    add_box(rects, "metal4", -35.0, 153.7, pbv[0] + 1.60, 157.3)
    add_box(rects, "metal4", -35.0, 153.7, -31.0, 176.5)
    b4g.add_via_45_array(rects, -33.0, 173.5, 2, 3)

    pbs = bias.port_world("vss")
    add_box(rects, "metal1", pbs[0] - 2.0, -2.7, pbs[0] + 2.0, pbs[1] + 0.35)
    add_via_12_array(rects, pbs[0], -1.8, 6, 3, pitch=0.60)
    b4g.add_via_234_array(rects, pbs[0], -1.8, 4, 2, pitch=0.80)
    add_box(rects, "metal4", pbs[0] - 2.0, -16.8, pbs[0] + 2.0, -1.0)
    b4g.add_via_45_array(rects, pbs[0], -14.0, 2, 3)

    bbias = dp_by["DEC_BIAS"]
    bvdd_b = bbias["strap"]["vdd_header_m5_box"]
    bvss_b = bbias["strap"]["vss_header_m5_box"]
    add_box(rects, "metal5", -14.0, bvss_b[1], bvss_b[0] + 2.0, bvss_b[3])
    add_box(rects, "metal5", -5.2, bvdd_b[1], bvdd_b[0] + 2.0, bvdd_b[3])
    y_bv_mid = 0.5 * (bvdd_b[1] + bvdd_b[3])
    b4g.add_via_45_array(rects, -3.2, y_bv_mid, 2, 2)
    add_box(rects, "metal4", -35.0, y_bv_mid - 1.8, -1.2, y_bv_mid + 1.8)
    b4g.add_via_45_array(rects, -33.0, y_bv_mid, 2, 2)

    # 4) Quiet PLL v2 + SSPD 5G + DEC_Q (VERBATIM FROM v2_roomy)
    bq = dp_by["DEC_Q"]
    qvdd_b = bq["strap"]["vdd_header_m5_box"]
    qvss_b = bq["strap"]["vss_header_m5_box"]
    add_box(rects, "metal5", 314.0, qvdd_b[1], 326.0, y_vco + 10.0)
    add_box(rects, "metal5", 220.0, -14.0, 234.0, qvss_b[3])
    add_box(rects, "metal5", 332.0, -14.0, 346.0, qvss_b[3])
    add_box(rects, "metal5", 182.8, qvdd_b[1], qvdd_b[0] + 2.0, qvdd_b[3])
    add_box(rects, "metal5", 182.8, -4.5, 186.2, qvdd_b[3])
    b4g.add_via_45_array(rects, 184.5, -2.5, 2, 2)
    add_box(rects, "metal4", 182.8, -35.5, 186.2, -0.5)
    b4g.add_via_45_array(rects, 184.5, -33.0, 2, 3)

    pssp_v = sspd.port_world("vdd")
    y_sv_c = grid(pssp_v[1] - 2.0)
    add_box(rects, "metal3", 298.8, y_sv_c - 1.6, pssp_v[0] + 0.5, pssp_v[1] + 0.45)
    add_via_34_array(rects, 301.2, y_sv_c, 5, 4, pitch=0.80)
    add_box(rects, "metal4", 298.8, y_sv_c - 1.9, 303.6, y_sv_c + 1.9)
    b4g.add_via_45_array(rects, 301.2, y_sv_c, 2, 2)
    add_box(rects, "metal5", 299.2, y_sv_c - 1.9, 316.0, y_sv_c + 1.9)

    pcp_v = cp.port_world("vdd")
    plf_v = lf.port_world("vdd")
    b4g.add_via_34(rects, plf_v[0], plf_v[1])
    b4g.add_wire_rect(rects, "metal4", [(plf_v[0], plf_v[1]), (293.4, plf_v[1]), (293.4, pcp_v[1])], 0.80)
    add_box(rects, "metal3", 292.0, pcp_v[1] - 1.0, pcp_v[0] + 0.27, pcp_v[1] + 1.0)
    add_via_34_array(rects, 293.4, pcp_v[1], 3, 3, pitch=0.80)
    b4g.add_via_45_array(rects, 293.4, pcp_v[1], 2, 2)
    add_box(rects, "metal5", 291.4, pcp_v[1] - 2.0, 316.0, pcp_v[1] + 2.0)

    pssp_s = sspd.port_world("vss")
    add_box(rects, "metal3", pssp_s[0] - 0.5, pssp_s[1] - 1.5, 394.6, pssp_s[1] + 1.5)
    add_via_34_array(rects, 392.0, pssp_s[1], 5, 4, pitch=0.80)
    add_box(rects, "metal4", 389.6, pssp_s[1] - 2.8, 394.6, pssp_s[1] + 2.8)
    b4g.add_via_45_array(rects, 392.0, pssp_s[1], 2, 3)

    pcp_s = cp.port_world("vss")
    add_box(rects, "metal3", pcp_s[0] - 0.5, pcp_s[1] - 1.0, 394.5, pcp_s[1] + 1.0)
    add_via_34_array(rects, 392.0, pcp_s[1], 3, 3, pitch=0.80)
    b4g.add_via_45_array(rects, 392.0, pcp_s[1], 2, 2)

    plf_s = lf.port_world("vss")
    add_box(rects, "metal3", 191.5, plf_s[1] - 1.4, plf_s[0] + 0.15, plf_s[1] + 1.4)
    add_via_34_array(rects, 193.3, plf_s[1], 4, 3, pitch=0.80)
    add_box(rects, "metal4", 191.5, -16.8, 195.1, plf_s[1] + 1.4)
    b4g.add_via_45_array(rects, 193.3, -14.0, 2, 3)

    # 5) 5G Clock Bay + Isolated VDD_A + DEC_A + DEC_A_S + DEC_D + DEC_D_E
    ba = dp_by["DEC_A"]
    avdd_b = ba["strap"]["vdd_header_m5_box"]
    y_vdda_hdr_lo = grid(avdd_b[1])
    y_vdda_hdr_hi = grid(core_h + 4.5)
    add_box(rects, "metal4", 450.0, y_vdda_hdr_lo, 470.0, core_h + 37.5)
    b4g.add_via_45_array(rects, 460.0, core_h + 33.0, 10, 4)
    b4g.add_via_45_array(rects, 460.0, grid(core_h + 0.5), 10, 4)
    add_box(rects, "metal5", 400.0, y_vdda_hdr_lo, 542.0, y_vdda_hdr_hi)
    add_box(rects, "metal5", 400.0, 386.0, 407.4, y_vdda_hdr_hi)
    add_box(rects, "metal5", 400.0, 396.0, 428.0, 609.5)
    add_box(rects, "metal5", 400.0, 562.0, 542.0, 604.0)
    add_box(rects, "metal5", 534.6, 365.5, 542.0, y_vdda_hdr_hi)
    add_box(rects, "metal5", 429.0, 378.0, 490.0, 390.0)
    add_box(rects, "metal5", 400.0, 396.0, 441.0, 414.0)
    add_box(rects, "metal5", 429.0, 378.0, 441.0, 414.0)
    add_box(rects, "metal5", 482.5, 365.5, 542.0, 379.5)
    add_box(rects, "metal5", 482.5, 365.5, 490.0, 390.0)

    # DEC_A_S (`3x4` at x=550..616, y=310..384): ZERO-VIA M5 North VDD_A -> x=534.6..542 & ZERO-VIA South VSS -> y=275.2..286!
    bas = dp_by["DEC_A_S"]
    asv_b = bas["strap"]["vdd_header_m5_box"]
    ass_b = bas["strap"]["vss_header_m5_box"]
    add_box(rects, "metal5", 534.6, asv_b[1], asv_b[0] + 4.0, asv_b[3])
    add_box(rects, "metal5", ass_b[0], 275.2, ass_b[0] + 14.0, ass_b[3])

    y_avss_m4_lo = grid(ba["oy"] + d2.Y_VSS_LO)
    y_avss_m4_hi = grid(ba["oy"] + d2.Y_VSS_HI)
    y_avss_c = grid(ba["oy"] + d2.Y_VSS)
    add_box(rects, "metal4", 389.0, y_avss_m4_lo, ba["ox"] + d2.TILE_X0 + 4.0, y_avss_m4_hi)
    add_box(rects, "metal4", 389.0, y_avss_c - 3.0, 405.5, y_avss_c + 3.0)
    b4g.add_via_45_array(rects, 392.5, y_avss_c, 3, 3)

    ppfd_v = pfd.port_world("vdd")
    add_box(rects, "metal3", 432.2, ppfd_v[1] - 0.9, ppfd_v[0] + 0.6, ppfd_v[1] + 0.9)
    add_via_34_array(rects, 433.6, ppfd_v[1], 3, 3, pitch=0.80)
    b4g.add_via_45_array(rects, 433.6, ppfd_v[1], 2, 2)

    pmon_v = mon.port_world("vdd")
    add_box(rects, "metal3", 402.0, pmon_v[1] - 1.2, pmon_v[0] + 0.6, pmon_v[1] + 1.2)
    add_via_34_array(rects, 403.7, pmon_v[1], 3, 3, pitch=0.80)
    b4g.add_via_45_array(rects, 403.7, pmon_v[1], 2, 2)

    add_box(rects, "metal4", 401.3, 386.2, 409.0, 390.2)
    add_box(rects, "metal4", 401.3, 386.2, 406.3, 420.0)
    b4g.add_via_45_array(rects, 403.7, 409.0, 3, 6)

    pdiv_s = div.port_world("vss")
    add_box(rects, "metal4", pdiv_s[0] - 2.0, 545.0, pdiv_s[0] + 2.0, 553.2)
    add_box(rects, "metal4", 389.0, 549.6, 530.5, 553.2)
    b4g.add_via_45_array(rects, 392.5, 551.4, 3, 2)

    pmon_s = mon.port_world("vss")
    add_box(rects, "metal3", pmon_s[0] - 1.2, 552.4, pmon_s[0] + 1.2, pmon_s[1] + 0.5)
    add_via_34_array(rects, pmon_s[0], 552.8, 3, 1, pitch=0.80)

    # DEC_D (`4x6` at x=440..532, y=434..548) & DEC_D_E (`3x11` at x=550..616, y=434..632)
    bd = dp_by["DEC_D"]
    dvss_b = bd["strap"]["vss_header_m5_box"]
    y_dvdd_m4_lo = grid(bd["oy"] + (bd["ny"] - 1) * py + d2.Y_VDD_LO)
    y_dvdd_m4_hi = grid(bd["oy"] + (bd["ny"] - 1) * py + d2.Y_VDD_HI)
    add_box(rects, "metal4", bd["ox"] + (bd["nx"] - 1) * px + d2.TILE_X1 - 2.0, y_dvdd_m4_lo, 541.8, y_dvdd_m4_hi)
    add_box(rects, "metal4", 538.8, y_dvdd_m4_lo, 541.8, core_h + 4.5)
    add_box(rects, "metal4", 538.8, core_h + 1.5, 558.0, core_h + 4.5)
    add_box(rects, "metal4", 554.4, core_h + 1.5, 558.0, core_h + 37.0)
    b4g.add_via_45_array(rects, 556.2, core_h + 33.0, 2, 3)

    add_box(rects, "metal5", 432.5, dvss_b[1], dvss_b[0] + 4.0, dvss_b[3] + 1.2)
    add_box(rects, "metal5", 432.5, dvss_b[1], 438.5, 553.2)
    b4g.add_via_45_array(rects, 435.5, 551.4, 3, 2)

    # DEC_D_E (`3x11`): North M5 VDD_D -> M4 bridge under North VSS ring -> North VDD_D rail;
    # South M4 VSS bar extends West under VDD_A M5 trunk (x=534.6..542.0) straight into DEC_D South M4 VSS bar!
    bde = dp_by["DEC_D_E"]
    dev_b = bde["strap"]["vdd_header_m5_box"]
    add_box(rects, "metal5", 574.0, dev_b[1], 592.0, core_h + 4.5)
    b4g.add_via_45_array(rects, 583.0, core_h + 1.0, 8, 3)
    add_box(rects, "metal4", 574.0, core_h - 1.5, 592.0, core_h + 37.5)
    b4g.add_via_45_array(rects, 583.0, core_h + 33.0, 8, 4)

    y_devss_m4_lo = grid(bde["oy"] + d2.Y_VSS_LO)
    y_devss_m4_hi = grid(bde["oy"] + d2.Y_VSS_HI)
    y_dvss_m4_lo = grid(bd["oy"] + d2.Y_VSS_LO)
    y_dvss_m4_hi = grid(bd["oy"] + d2.Y_VSS_HI)
    # Stepped M4 VSS bridge under VDD_A East M5 trunk (x=534.6..542.0): keeps DEC_D_E entry strictly in y_local=0.30..2.10
    # (1.00 um clear below DEC_D_E MIM top-plate metal4 starting at y_local=3.10!)
    add_box(rects, "metal4", bd["ox"] + (bd["nx"] - 1) * px + d2.TILE_X1 - 2.0, y_dvss_m4_lo, 548.0, y_dvss_m4_hi)
    add_box(rects, "metal4", 544.0, y_devss_m4_lo, bde["ox"] + d2.TILE_X0 + 2.0, y_devss_m4_hi)

    # pfd_5g_prog.vss -> straight North into DEC_D row-0 M4 VSS bar!
    ppfd_s = pfd.port_world("vss")
    add_box(rects, "metal3", ppfd_s[0] - 0.5, ppfd_s[1] - 0.9, 490.5, ppfd_s[1] + 0.9)
    add_via_34_array(rects, 489.0, ppfd_s[1], 3, 2, pitch=0.80)
    add_box(rects, "metal4", 487.8, ppfd_s[1] - 1.0, 490.2, y_dvss_m4_hi)

    # tx_qdiv2_5g (`y=289..426.6`) VDD_A & VSS pads strictly at y>=284.4 & <= ptq+0.35 (clear of internal M3 @ 290.9!)
    ptq_v = tq.port_world("vdd")
    ptq_s = tq.port_world("vss")
    add_box(rects, "metal3", ptq_v[0] - 1.8, 284.4, ptq_v[0] + 1.8, ptq_v[1] + 0.35)
    add_via_34_array(rects, ptq_v[0] - 0.5, 286.8, 8, 4, pitch=0.80)
    add_box(rects, "metal4", ptq_v[0] - 3.6, 284.4, ptq_v[0] + 2.6, 289.2)
    b4g.add_via_45_array(rects, ptq_v[0] - 0.5, 286.8, 3, 2)
    add_box(rects, "metal5", ptq_v[0] - 3.5, 284.4, ptq_v[0] + 2.5, 379.5)

    # clk_host_5g.vss + East M5 VSS Highway (`y=275.2..286.0`, >=2.22 um clear above tx_sst_v6_r2 internal M5 @ 272.98!)
    add_box(rects, "metal5", 395.0, 304.0, 491.1, 312.4)
    add_box(rects, "metal5", 488.9, 310.0, 512.0, 324.0)
    add_box(rects, "metal5", 498.0, 275.2, 512.0, 324.0)
    add_box(rects, "metal5", 395.0, 275.2, 512.0, 282.0)
    add_box(rects, "metal5", 534.0, 275.2, core_w + 14.0, 286.0)
    # Bridge tx_qdiv2_5g.vss (530.2, 289.3) South into East M5 VSS Highway!
    add_box(rects, "metal3", ptq_s[0] - 1.3, 285.2, ptq_s[0] + 1.3, ptq_s[1] + 0.35)
    add_via_34_array(rects, ptq_s[0] - 0.9, 286.8, 5, 4, pitch=0.80)
    add_box(rects, "metal4", ptq_s[0] - 2.8, 284.4, ptq_s[0] + 1.2, 289.2)
    b4g.add_via_45_array(rects, ptq_s[0] - 0.9, 286.8, 2, 2)
    add_box(rects, "metal5", ptq_s[0] - 2.8, 275.2, 536.5, 289.0)

    # 6) NEW TX SST v6 R2 (38.0 mA FF+85C peak!) + DEC_TX_E (`1x9`) + South TX HS I/O (`io_tx_p/n`) + `esd_clamp_tx`!
    #    - VSS: FULL-HEIGHT ZERO-VIA M5 merge of tx_sst_v6_r2's West M5 VSS rail (x=408..410.6, y=6..273.4)
    #           directly into 24 um Central M5 VSS Spine (x=373..397) AND South 16 um M5 VSS Ring (y=-23..-7)!
    add_box(rects, "metal5", 395.0, -14.0, 410.8, 276.0)
    #    - VDD_TX: DUAL ultra-wide M4/M5 parallel trunks (`76 um` combined width, 108 top-level via4 cuts strictly at y<0 -> ZERO subcell via4 overlap!)
    #      feeding tx_sst_v6_r2's South M5 VDD spine (y=1.6..4.0, x=442..671) straight from South VDD_TX rail (y=-40..-26):
    #      * West heavy trunk (x=442..476, 34 um wide — via4 16x2 @ y=-2.5 spans -4.2..-0.8: clear of tx>=0 & VSS<=-7!)
    add_box(rects, "metal5", 442.0, -5.0, 476.0, 4.0)
    b4g.add_via_45_array(rects, 459.0, -2.5, 16, 2)
    add_box(rects, "metal4", 442.0, -39.0, 476.0, -0.3)
    b4g.add_via_45_array(rects, 459.0, -33.0, 16, 4)
    #      * East heavy trunk (x=626..668, 42 um wide — via4 20x2 @ y=-2.5 spans -4.2..-0.8: clear of tx>=0 & VSS<=-7!)
    add_box(rects, "metal5", 626.0, -5.0, 668.0, 4.0)
    b4g.add_via_45_array(rects, 647.0, -2.5, 20, 2)
    add_box(rects, "metal4", 626.0, -39.0, 668.0, -0.3)
    b4g.add_via_45_array(rects, 647.0, -33.0, 20, 4)

    #    - DEC_TX_E (`1x9` at x=675..697, y=4..174): South VSS -> South VSS ring; South VDD -> M4 bridge -> South VDD_TX!
    btxe = dp_by["DEC_TX_E"]
    txev_b = btxe["strap"]["vdd_header_m5_box"]
    txes_b = btxe["strap"]["vss_header_m5_box"]
    x_txev_c = 0.5 * (txev_b[0] + txev_b[2])
    add_box(rects, "metal5", txes_b[0], -14.0, txes_b[2], txes_b[3])
    add_box(rects, "metal5", txev_b[0], -4.5, txev_b[2], txev_b[3])
    b4g.add_via_45_array(rects, x_txev_c, -2.5, 2, 2)
    add_box(rects, "metal4", x_txev_c - 2.3, -36.5, x_txev_c + 2.3, -0.5)
    b4g.add_via_45_array(rects, x_txev_c, -33.0, 2, 3)

    #    - South TX HS I/O (`io_tx_p` x=437..515 + `io_tx_n` x=519..597, 4 um gap!) + `esd_clamp_tx` (`x=604..703`, M5=0%):
    #      * io_tx_p.vdd (510.5, -51.2) + io_tx_n.vdd (523.5, -51.2): 18 um M4 bridge straight North to South VDD_TX!
    add_box(rects, "metal4", 508.0, -53.2, 526.0, -28.0)
    b4g.add_via_45_array(rects, 517.0, -33.0, 8, 4)
    #      * esd_clamp_tx.vdd (604..703, y=-48.5..-44.5): 20 um M4 bridge straight North to South VDD_TX (x=604..624, >=6.9 um West of East trunk via4!)
    add_box(rects, "metal4", 604.0, -48.5, 664.0, -44.5)  # Covers esd_clamp_tx.vdd port (658, -45.5) along its M4 bar!
    add_box(rects, "metal4", 604.0, -48.5, 624.0, -28.0)
    b4g.add_via_45_array(rects, 614.0, -33.0, 10, 4)
    #      * io_tx_p.vss + io_tx_n.vss (M4 bar strictly inside x=420..602.8 -> NEVER crosses esd_clamp_tx >= 604 on M4!):
    #        West end -> ZERO-VIA 16 um M5 West return (x=418..434, y=-87..-14) -> South VSS Ring!
    #        East end (x=600.5 in 7 um bay between io_tx_n<=597 & esd_clamp_tx>=604!) hops to M5 (M5=0% inside esd_clamp_tx!)
    add_box(rects, "metal4", 420.0, -86.2, 602.8, -82.4)
    b4g.add_via_45_array(rects, 426.0, -84.3, 6, 2)
    add_box(rects, "metal5", 418.0, -87.0, 434.0, -14.0)    # ZERO-VIA West M5 VSS return strictly West of VDD_TX (x>=438)!
    b4g.add_via_45_array(rects, 600.5, -84.3, 2, 2)
    add_box(rects, "metal5", 598.0, -87.0, 700.0, -81.8)    # M5=0% inside esd_clamp_tx -> zero M4 spacing interaction!
    add_box(rects, "metal4", 654.0, -106.0, 700.0, -102.0)  # Top-level M4 strap covering esd_clamp_tx.vss port (658,-105.5)!
    b4g.add_via_45_array(rects, 688.0, -104.0, 6, 2)
    add_box(rects, "metal5", 680.0, -106.0, 700.0, -81.8)   # Connects M5 cross-bar down to esd_clamp_tx.vss!

    # 7) RX Top 5G (51.66 mA peak!) + DEC_RX_S (`9x2`) + `esd_clamp_rx` (`MY`, M5=0%) + East RX HS I/O (`io_rx_n/p`)!
    add_box(rects, "metal5", x_rx + 0.2, 98.0, x_rx + 225.2, 138.0)
    b4g.add_via_45_array(rects, x_rx + 221.3, 129.8, 4, 9)
    add_box(rects, "metal4", x_rx + 217.8, 121.8, x_rx + 242.0, 137.8)
    b4g.add_via_45_array(rects, x_rx + 239.4, 129.8, 3, 9)
    b4g.add_via_45_array(rects, x_rx + 221.3, 106.9, 4, 9)
    add_box(rects, "metal4", x_rx + 217.8, 98.2, x_rx + 242.0, 115.6)
    b4g.add_via_45_array(rects, x_rx + 239.4, 106.9, 3, 9)
    add_box(rects, "metal5", x_rx + 236.6, 98.0, x_rx + 298.0, 138.0)
    add_box(rects, "metal5", x_rx + 236.6, 114.0, core_w + 5.0, 138.0)
    add_box(rects, "metal5", x_rx + 314.0, 114.0, core_w + 5.0, 150.0)
    b4g.add_via_45_array(rects, core_w + 1.0, 132.0, 4, 18)
    add_box(rects, "metal4", core_w - 3.0, 114.0, core_w + 38.0, 150.0)
    b4g.add_via_45_array(rects, core_w + 33.0, 132.0, 4, 18)
    # South-West Parallel Feed -> South VDD_RX rail
    add_box(rects, "metal5", x_rx - 12.4, 98.0, x_rx + 2.4, 136.6)
    add_box(rects, "metal5", x_rx - 12.4, -4.9, x_rx - 2.0, 136.6)
    add_box(rects, "metal5", x_rx - 12.4, -4.9, x_rx + 19.5, -1.1)
    add_box(rects, "metal5", x_rx - 12.4, -4.9, x_rx - 2.0, 7.0)
    b4g.add_via_45_array(rects, x_rx + 4.0, -3.0, 16, 2)
    b4g.add_via_45_array(rects, x_rx - 7.2, 3.0, 5, 3)
    add_box(rects, "metal4", x_rx - 12.0, -37.0, x_rx + 18.5, -1.2)
    add_box(rects, "metal4", x_rx - 12.0, -3.0, x_rx - 2.4, 6.0)
    b4g.add_via_45_array(rects, x_rx + 4.0, -33.0, 16, 4)

    # RX VSS Highway (55.4 um M5 y=39.5..94.9) + South leg (x=910..948, clear of DEC_RX_S<=906 & esd_clamp_rx.vdd x=955..987!)
    add_box(rects, "metal5", x_rx + 0.1, 39.5, core_w + 23.0, 94.9)
    add_box(rects, "metal5", 908.0, -14.0, 946.0, 50.0)
    add_box(rects, "metal5", x_rx + 228.2, 259.0, x_rx + 234.2, 276.5)

    brxs = dp_by["DEC_RX_S"]
    rxsv_b = brxs["strap"]["vdd_header_m5_box"]
    rxss_b = brxs["strap"]["vss_header_m5_box"]
    add_box(rects, "metal5", x_rx - 4.0, rxsv_b[1], rxsv_b[0] + 4.0, rxsv_b[3])
    add_box(rects, "metal5", x_rx + 70.0, -14.0, x_rx + 84.0, rxss_b[3])
    add_box(rects, "metal5", x_rx + 160.0, -14.0, x_rx + 174.0, rxss_b[3])

    # esd_clamp_rx (`MY` @ x=922..1021, y=-2.0..59.5, M5=0%):
    #   - North M4 vss bar (y=55.5..59.5) sits DEAD UNDER RX M5 VSS highway -> 20x2 via4 @ y=57.5 (>=0.70 um clear below bias_ictle!)
    #   - South M4 vdd bar (y=-2.0..2.0) -> 32 um M4 straight South (x=955..987) -> South VDD_RX M5 rail (y=-33)!
    b4g.add_via_45_array(rects, 972.0, 57.5, 20, 2)
    add_box(rects, "metal4", 955.0, -37.0, 987.0, 2.0)
    b4g.add_via_45_array(rects, 971.0, -33.0, 14, 4)

    # East RX HS I/O (`io_rx_n` y=24..102 + `io_rx_p` y=106..184, 4 um gap!) Power/Ground Ties:
    #   - io_rx_n.vdd (1084.5, 97.5) + io_rx_p.vdd (1084.5, 110.5): 18 um M4 bridge straight West -> East VDD_RX M5!
    add_box(rects, "metal4", core_w + 28.0, 95.0, core_w + 55.0, 113.0)
    b4g.add_via_45_array(rects, core_w + 33.0, 104.0, 4, 8)
    #   - io_rx_n.vss + io_rx_p.vss (M4 bar x=1116.08..1119.08, y=33..175 -> STRICTLY M4 inside IO cells!):
    #     Extend vertically to y=12..196 -> dual wide 8 um M4 underpasses below io_rx_n (y=12..20) & above io_rx_p (y=188..196)
    #     straight West UNDER East VDD_RX M5 into East 16 um M5 VSS Ring (`x=core_w+15`)!
    add_box(rects, "metal4", core_w + 83.6, 12.0, core_w + 87.6, 196.0)
    add_box(rects, "metal4", core_w + 10.0, 12.0, core_w + 87.6, 20.0)
    b4g.add_via_45_array(rects, core_w + 15.0, 16.0, 4, 3)
    add_box(rects, "metal4", core_w + 10.0, 188.0, core_w + 87.6, 196.0)
    b4g.add_via_45_array(rects, core_w + 15.0, 192.0, 4, 3)

    # 8) Digital Top v4p1 (ALL 10 East VGND + ALL 9 East VPWR M5 stripes!)
    x_dig_e = grid(dig.x + dig.w - 3.5)
    vgnd_ys = (15.2, 51.2, 87.2, 123.2, 159.2, 195.2, 231.2, 267.2, 303.2, 339.2)
    vpwr_ys = (33.2, 69.2, 105.2, 141.2, 177.2, 213.2, 249.2, 285.2, 321.2)
    for yl in vgnd_ys:
        if yl < dig.h - 2.0:
            yc = grid(dig.y + yl)
            b4g.add_wire_rect(rects, "metal5", [(x_dig_e, yc), (core_w + 14.0, yc)], 2.00)
    for yl in vpwr_ys:
        if yl < dig.h - 2.0:
            yc = grid(dig.y + yl)
            b4g.add_wire_rect(rects, "metal5", [(x_dig_e, yc), (core_w + 3.0, yc)], 2.40)
            b4g.add_via_45_array(rects, core_w + 2.5, yc, 2, 2)
            b4g.add_wire_rect(rects, "metal4", [(core_w + 2.5, yc), (core_w + 33.0, yc)], 3.20)
            b4g.add_via_45_array(rects, core_w + 33.0, yc, 2, 2)

    # =========================================================================
    # 3. Route ALL Inter-Macro Clocks, PLL v2, SSPD, Monitor, BIAS, Data, Control & HS I/O!
    # =========================================================================
    routed_metrics: dict[str, dict] = {}
    routed_lines_plot: list[tuple[str, str, list[tuple[float, float]]]] = []
    expected_nets: list[tuple[str, list[tuple[str, str, str]]]] = []

    # 3a. 33-bit RX Data / Edge / Word Clock (`rx_top_5g` North <-> `digital_v4` South, EXACT 0 crossings!)
    rx_pairs = [("wclk", "rx_word_clk")] + [(f"wd{i}", f"rx_phys[{i}]") for i in range(16)] + [(f"we{i}", f"rx_phys[{16+i}]") for i in range(16)]
    rx_coords = []
    rx_wl = 0.0
    rx_max_dx = 0.0
    y_ch_lo = rx.y + rx.h + 2.0
    y_ch_hi = dig.y - 2.0
    y_dig_via = grid(dig.y - 0.55)
    for idx, (rp, dp) in enumerate(rx_pairs):
        p0 = rx.port_world(rp)
        p1 = dig.port_world(dp)
        rx_coords.append((p0[0], p1[0]))
        dx = abs(p0[0] - p1[0])
        rx_max_dx = max(rx_max_dx, dx)
        if dx < 0.35:
            xm = grid(p1[0])
            wl = route_poly(rects, p0, (xm, y_dig_via, "metal2"), [
                ((p0[0], p0[1]), (xm, p0[1]), "metal4"),
                ((xm, p0[1]), (xm, y_dig_via), "metal4"),
            ], width=0.38)
            b4g.add_wire_rect(rects, "metal2", [(xm, y_dig_via), (p1[0], p1[1] + 0.18)], 0.16)
            routed_lines_plot.append(("rx_data", "#1f77b4", [(p0[0], p0[1]), (p1[0], p1[1])]))
        else:
            yt = grid(y_ch_lo + (idx % 20) * ((y_ch_hi - y_ch_lo) / 20.0))
            v_l = "metal4" if idx % 2 == 0 else "metal2"
            wl = route_poly(rects, p0, (p1[0], y_dig_via, "metal2"), [
                ((p0[0], p0[1]), (p0[0], yt), v_l),
                ((p0[0], yt), (p1[0], yt), "metal3"),
                ((p1[0], yt), (p1[0], y_dig_via), v_l),
            ], width=0.34)
            b4g.add_wire_rect(rects, "metal2", [(p1[0], y_dig_via), (p1[0], p1[1] + 0.18)], 0.16)
            routed_lines_plot.append(("rx_data", "#1f77b4", [(p0[0], p0[1]), (p0[0], yt), (p1[0], yt), (p1[0], p1[1])]))
        rx_wl += wl
        expected_nets.append((f"rx_{rp}", [("rx_top_5g", rp, p0[2]), ("digital_v4", dp, p1[2])]))
    rx_crossings = count_1d_crossings(rx_coords)
    routed_metrics["rx_data_33b"] = {
        "nets": len(rx_pairs), "crossings": rx_crossings,
        "max_dx_um": round(rx_max_dx, 2), "total_wl_um": round(rx_wl, 1),
    }

    # 3b. 17-bit TX Data / Word Clock (`tx_sst_v6_r2` East <-> `digital_v4` South-West)
    # Order din0..15 then clk250_out so xt is monotonic with digital X (664.6..708.8), allowing zero-conflict X-interval track reuse!
    tx_pairs = [(f"din{i}", f"tx_capture_data[{i}]") for i in range(16)] + [("clk250_out", "tx_word_clk")]
    tx_dig_xs = [dig.port_world(dp)[0] for _, dp in tx_pairs]
    tx_xts: list[float] = []
    xc = 674.40
    while len(tx_xts) < len(tx_pairs):
        if all(abs(xc - dx) >= 0.90 for dx in tx_dig_xs) and all(abs(xc - prev) >= 0.86 for prev in tx_xts):
            tx_xts.append(grid(xc))
            xc += 0.86
        else:
            xc += 0.10
    tx_wl = 0.0
    for idx, (tp, dp) in enumerate(tx_pairs):
        p0 = tx.port_world(tp)
        p1 = dig.port_world(dp)
        xt = tx_xts[idx]
        # Band 1 (South of clk2p5, 274.10..278.10 @ 0.80): din0..3 (x<=677.0) share tracks 0..3 with din6..9 (x>=680.6, >=3.6 um apart!),
        #   din4..5 take tracks 4..5 (277.30, 278.10).
        # Band 2 (North of clk2p5, 283.80..288.42 @ 0.77): din10..15 + clk250_out (x=685..708.8, strictly ABOVE clk2p5 <= 282.60 & BELOW y_dig_via!)
        if idx < 6:
            yt = grid(274.10 + idx * 0.80)
        elif idx < 10:
            yt = grid(274.10 + (idx - 6) * 0.80)
        else:
            yt = grid(283.80 + (idx - 10) * 0.77)
        wl = route_poly(rects, p0, (p1[0], y_dig_via, "metal2"), [
            ((p0[0], p0[1]), (xt, p0[1]), "metal3"),
            ((xt, p0[1]), (xt, yt), "metal4"),
            ((xt, yt), (p1[0], yt), "metal3"),
            ((p1[0], yt), (p1[0], y_dig_via), "metal4"),
        ], width=0.32)
        b4g.add_wire_rect(rects, "metal2", [(p1[0], y_dig_via), (p1[0], p1[1] + 0.18)], 0.16)
        tx_wl += wl
        routed_lines_plot.append(("tx_data", "#2ca02c", [(p0[0], p0[1]), (xt, p0[1]), (xt, yt), (p1[0], yt), (p1[0], p1[1])]))
        expected_nets.append((f"tx_{tp}", [("tx_sst_v6_r2", tp, p0[2]), ("digital_v4", dp, p1[2])]))
    routed_metrics["tx_data_17b"] = {
        "nets": len(tx_pairs), "total_wl_um": round(tx_wl, 1), "avg_wl_um": round(tx_wl / len(tx_pairs), 1),
    }

    # 3c. Mirror-Symmetric 2.5 GHz CML I/Q (`lc_vco_oct R90` -> `clk_host_5g` + `sspd_5g`, VERBATIM FROM v2_roomy!)
    iq_cml_wl = 0.0
    cml_cfg = [
        ("ip", 373.8, 307.0, 443.8, "clkp"),
        ("in", 375.2, 308.4, 444.8, "clkn"),
        ("qp", 373.8, 377.2, 444.8, None),
        ("qn", 375.2, 378.6, 443.8, None),
    ]
    for nm, x_v, y_h, x_in, sspd_pn in cml_cfg:
        p0 = vco.port_world(nm)
        p1 = clk.port_world(nm)
        wl = route_poly(rects, p0, (x_in, p1[1], "metal3"), [
            ((p0[0], p0[1]), (x_v, p0[1]), "metal4"),
            ((x_v, p0[1]), (x_v, y_h), "metal4"),
            ((x_v, y_h), (x_in, y_h), "metal3"),
            ((x_in, y_h), (x_in, p1[1]), "metal4"),
        ], width=0.40)
        b4g.add_wire_rect(rects, "metal3", [(x_in, p1[1]), (p1[0], p1[1])], 0.32)
        iq_cml_wl += wl + abs(p1[0] - x_in)
        routed_lines_plot.append(("clk_2p5g_cml", "#d62728", [(p0[0], p0[1]), (x_v, p0[1]), (x_v, y_h), (x_in, y_h), (x_in, p1[1]), (p1[0], p1[1])]))
        net_pins = [("lc_vco_oct", nm, p0[2]), ("clk_host_5g", nm, p1[2])]
        if sspd_pn is not None:
            ps_ck = sspd.port_world(sspd_pn)
            route_poly(rects, (x_v, y_h, "metal4"), ps_ck, [
                ((x_v, y_h), (x_v, ps_ck[1]), "metal4"),
                ((x_v, ps_ck[1]), (ps_ck[0], ps_ck[1]), "metal3"),
            ], width=0.38)
            routed_lines_plot.append(("clk_2p5g_cml", "#d62728", [(x_v, y_h), (x_v, ps_ck[1]), (ps_ck[0], ps_ck[1])]))
            net_pins.append(("sspd_5g", sspd_pn, ps_ck[2]))
        expected_nets.append((f"vco_{nm}", net_pins))
    routed_metrics["clk_2p5g_vco_to_host"] = {
        "nets": 4, "total_wl_um": round(iq_cml_wl, 1), "avg_hop_um": round(iq_cml_wl / 4.0, 1),
    }

    # 3d. 2.5 GHz CMOS I/Q Hub (`clk_host_5g` East -> `rx_top_5g` + `tx_qdiv2_5g` + `div_ab_5g_v2`)
    # Horizontal M3 bus to RX runs in y=279.5..282.8 (cleanly between txclk_phi<=278.0 & tx_qdiv2 pads>=284.4!)
    iq_rx_wl = 0.0
    iq_hub = [
        ("ic_p", "ip", "dp", "clkp"),
        ("ic_n", "in", "dn", "clkn"),
        ("qc_p", "qp", "ep", None),
        ("qc_n", "qn", "en", None),
    ]
    for idx, (src_nm, rx_nm, tq_nm, div_nm) in enumerate(iq_hub):
        p0 = clk.port_world(src_nm)
        p_rx = rx.port_world(rx_nm)
        p_tq = tq.port_world(tq_nm)
        x_w = grid(501.4 + idx * 1.40)
        y_m = grid(279.60 + idx * 1.00)
        x_e = grid(x_rx - 5.0 + idx * 1.30)  # 705.0 .. 708.9
        wl = route_poly(rects, p0, p_rx, [
            ((p0[0], p0[1]), (x_w, p0[1]), "metal3"),
            ((x_w, p0[1]), (x_w, y_m), "metal4"),
            ((x_w, y_m), (x_e, y_m), "metal3"),
            ((x_e, y_m), (x_e, p_rx[1]), "metal4"),
            ((x_e, p_rx[1]), (p_rx[0], p_rx[1]), "metal3"),
        ], width=0.44)
        iq_rx_wl += wl
        routed_lines_plot.append(("clk_2p5g_rx", "#9467bd", [(p0[0], p0[1]), (x_w, p0[1]), (x_w, y_m), (x_e, y_m), (x_e, p_rx[1]), (p_rx[0], p_rx[1])]))
        # tx_qdiv2_5g sits at y=289..426.6 -> top tap y_n=428.0..430.4 (leaves 431.6..432.5 open for pll_ref/rst_b below DEC_D=434!)
        y_n = grid(428.0 + idx * 0.80)
        route_poly(rects, (x_w, p0[1], "metal4"), (p_tq[0], 426.9, "metal3"), [
            ((x_w, p0[1]), (x_w, y_n), "metal4"),
            ((x_w, y_n), (p_tq[0], y_n), "metal3"),
            ((p_tq[0], y_n), (p_tq[0], 426.9), "metal4"),
        ], width=0.38)
        b4g.add_wire_rect(rects, "metal3", [(p_tq[0], 426.9), (p_tq[0], p_tq[1])], 0.34)
        pins_net = [("clk_host_5g", src_nm, p0[2]), ("rx_top_5g", rx_nm, p_rx[2]), ("tx_qdiv2_5g", tq_nm, p_tq[2])]
        if div_nm:
            p_dv = div.port_world(div_nm)
            y_dv = grid(381.4 + idx * 1.60)
            route_poly(rects, (x_w, y_dv, "metal4"), (p_dv[0], y_dv, "metal4"), [
                ((x_w, y_dv), (p_dv[0], y_dv), "metal3"),
            ], width=0.40)
            b4g.add_via_45(rects, p_dv[0], y_dv)
            b4g.add_wire_rect(rects, "metal5", [(p_dv[0], y_dv), (p_dv[0], p_dv[1])], 2.00)
            b4g.add_via_45(rects, p_dv[0], p_dv[1])
            pins_net.append(("div_ab_5g_v2", div_nm, p_dv[2]))
        expected_nets.append((f"clk2p5_{src_nm}", pins_net))
    routed_metrics["clk_2p5g_host_to_rx"] = {
        "nets": 4, "total_wl_um": round(iq_rx_wl, 1), "avg_hop_um": round(iq_rx_wl / 4.0, 1),
    }

    # 3e. 1.25 GHz 4-Phase TX Clocks (`tx_qdiv2_5g` West -> `tx_sst_v6_r2` North `phi0..270` @ x=619.2..621.75!)
    # Matched horizontal M3 bus in y=275.0..278.0 (1.00 um pitch, strictly between tx_sst<=273.4 & clk2p5>=279.5!)
    tx_clk_wl = 0.0
    for idx, (qp, tp) in enumerate([("ckd0", "phi0"), ("ckd1", "phi90"), ("ckd2", "phi180"), ("ckd3", "phi270")]):
        p0 = tq.port_world(qp)
        p1 = tx.port_world(tp)
        xt = grid(512.1 - idx * 1.30)
        yt = grid(275.0 + idx * 1.00)
        wl = route_poly(rects, p0, p1, [
            ((p0[0], p0[1]), (xt, p0[1]), "metal4"),
            ((xt, p0[1]), (xt, yt), "metal4"),
            ((xt, yt), (p1[0], yt), "metal3"),
            ((p1[0], yt), (p1[0], p1[1]), "metal4"),
        ], width=0.38)
        tx_clk_wl += wl
        routed_lines_plot.append(("clk_1p25g_tx", "#ff7f0e", [(p0[0], p0[1]), (xt, p0[1]), (xt, yt), (p1[0], yt), (p1[0], p1[1])]))
        expected_nets.append((f"txclk_{tp}", [("tx_qdiv2_5g", qp, p0[2]), ("tx_sst_v6_r2", tp, p1[2])]))
    routed_metrics["clk_1p25g_qdiv_to_tx"] = {
        "nets": 4, "total_wl_um": round(tx_clk_wl, 1), "avg_hop_um": round(tx_clk_wl / 4.0, 1),
    }

    # 3f. Upgraded 5G PLL v2 + SSPD + Monitor + VCO Coarse-Code Loop Routing
    p_lf_cp, p_cp_vc, p_ss_vc = lf.port_world("vctrl_cp"), cp.port_world("vctrl"), sspd.port_world("vctrl_ss")
    y_cp_gap = grid(cp.y + cp.h + 0.85)
    x_vcp_bus = 294.50
    vctrl_cp_wl = route_poly(rects, p_lf_cp, p_cp_vc, [
        ((p_lf_cp[0], p_lf_cp[1]), (x_vcp_bus, p_lf_cp[1]), "metal4"),
        ((x_vcp_bus, p_lf_cp[1]), (x_vcp_bus, y_cp_gap), "metal4"),
        ((x_vcp_bus, y_cp_gap), (p_cp_vc[0], y_cp_gap), "metal3"),
        ((p_cp_vc[0], y_cp_gap), (p_cp_vc[0], p_cp_vc[1]), "metal4"),
    ], width=0.36)
    route_poly(rects, (x_vcp_bus, y_cp_gap, "metal4"), p_ss_vc, [
        ((x_vcp_bus, y_cp_gap), (x_vcp_bus, p_ss_vc[1]), "metal4"),
        ((x_vcp_bus, p_ss_vc[1]), (p_ss_vc[0], p_ss_vc[1]), "metal3"),
    ], width=0.36)
    expected_nets.append(("pll_vctrl_cp", [("cp_5g_prog", "vctrl", p_cp_vc[2]), ("sspd_5g", "vctrl_ss", p_ss_vc[2]), ("lf_5g_prog", "vctrl_cp", p_lf_cp[2])]))

    p_lf_vc, p_vc, p_mon_z = lf.port_world("vctrl"), vco.port_world("vctrl"), mon.port_world("z")
    y_vc_ch = grid(y_vco - 2.20)
    vctrl_wl = route_poly(rects, p_lf_vc, p_vc, [
        ((p_lf_vc[0], p_lf_vc[1]), (p_lf_vc[0], y_vc_ch), "metal4"),
        ((p_lf_vc[0], y_vc_ch), (p_vc[0], y_vc_ch), "metal3"),
        ((p_vc[0], y_vc_ch), (p_vc[0], p_vc[1]), "metal2"),
    ], width=0.44)
    routed_lines_plot.append(("pll_vctrl", "#e377c2", [(p_lf_vc[0], p_lf_vc[1]), (p_lf_vc[0], y_vc_ch), (p_vc[0], y_vc_ch), (p_vc[0], p_vc[1])]))
    route_poly(rects, (p_lf_vc[0], y_vc_ch, "metal3"), p_mon_z, [
        ((p_lf_vc[0], y_vc_ch), (377.4, y_vc_ch), "metal3"),
        ((377.4, y_vc_ch), (377.4, 611.12), "metal4"),
        ((377.4, 611.12), (p_mon_z[0], 611.12), "metal3"),
        ((p_mon_z[0], 611.12), (p_mon_z[0], p_mon_z[1]), "metal4"),
    ], width=0.34)
    expected_nets.append(("pll_vctrl", [("lf_5g_prog", "vctrl", p_lf_vc[2]), ("lc_vco_oct", "vctrl", p_vc[2]), ("pll_mon_5g", "z", p_mon_z[2])]))

    p_div_fb, p_pfd_fb = div.port_world("fb250"), pfd.port_world("fb")
    fb_wl = route_poly(rects, p_div_fb, p_pfd_fb, [
        ((p_div_fb[0], p_div_fb[1]), (p_div_fb[0], 547.0), "metal4"),
        ((p_div_fb[0], 547.0), (435.8, 547.0), "metal3"),
        ((435.8, 547.0), (435.8, 417.4), "metal4"),
        ((435.8, 417.4), (483.2, 417.4), "metal3"),
        ((483.2, 417.4), (483.2, p_pfd_fb[1]), "metal4"),
        ((483.2, p_pfd_fb[1]), (p_pfd_fb[0], p_pfd_fb[1]), "metal2"),
    ], width=0.34)
    routed_lines_plot.append(("pll_fb250", "#8c564b", [
        (p_div_fb[0], p_div_fb[1]), (p_div_fb[0], 547.0), (435.8, 547.0),
        (435.8, 417.4), (483.2, 417.4), (483.2, p_pfd_fb[1]), (p_pfd_fb[0], p_pfd_fb[1]),
    ]))
    expected_nets.append(("pll_fb250", [("div_ab_5g_v2", "fb250", p_div_fb[2]), ("pfd_5g_prog", "fb", p_pfd_fb[2])]))

    pfd_cp_sigs = [
        ("up",   441.2, +0.45, 379.50, 378.4, 353.0, grid(cp.y + 2.10), True),
        ("up_b", 440.3, -0.45, 380.35, 379.3, 354.2, grid(cp.y + 3.00), False),
        ("dn",   439.4, +0.45, 384.05, 380.2, 355.4, grid(cp.y + 3.90), True),
        ("dn_b", 438.5, -0.45, 384.90, 381.1, 356.6, grid(cp.y + 4.80), False),
    ]
    for nm_u, x_pfd, dy_pfd, y_ch, x_moat, x_cp, y_cp_f, to_mon in pfd_cp_sigs:
        pu0, pu1 = pfd.port_world(nm_u), cp.port_world(nm_u)
        y_pfd_f = grid(pu0[1] + dy_pfd)
        xj_pfd = grid(x_pfd + 0.55)
        b4g.add_wire_rect(rects, "metal2", [(pu0[0], pu0[1]), (xj_pfd, pu0[1]), (xj_pfd, y_pfd_f), (x_pfd, y_pfd_f)], 0.24)
        route_poly(rects, (x_pfd, y_pfd_f, "metal2"), (x_cp, y_cp_f, "metal2"), [
            ((x_pfd, y_pfd_f), (x_pfd, y_ch), "metal4"),
            ((x_pfd, y_ch), (x_moat, y_ch), "metal3"),
            ((x_moat, y_ch), (x_moat, y_cp_f), "metal4"),
            ((x_moat, y_cp_f), (x_cp, y_cp_f), "metal3"),
        ], width=0.32)
        xj_cp = grid(x_cp - 0.55)
        b4g.add_wire_rect(rects, "metal2", [(x_cp, y_cp_f), (xj_cp, y_cp_f), (xj_cp, pu1[1]), (pu1[0], pu1[1])], 0.24)
        pins_u = [("pfd_5g_prog", nm_u, pu0[2]), ("cp_5g_prog", nm_u, pu1[2])]
        if to_mon:
            pm_u = mon.port_world(nm_u)
            x_up_n = 436.7 if nm_u == "up" else 437.6
            y_up_top = 547.0 if nm_u == "up" else 547.95
            x_mon_e = 538.0 if nm_u == "up" else 538.6
            route_poly(rects, (x_pfd, y_pfd_f, "metal4"), pm_u, [
                ((x_pfd, y_pfd_f), (x_up_n, y_pfd_f), "metal3"),
                ((x_up_n, y_pfd_f), (x_up_n, y_up_top), "metal4"),
                ((x_up_n, y_up_top), (x_mon_e, y_up_top), "metal3"),
                ((x_mon_e, y_up_top), (x_mon_e, pm_u[1]), "metal2"),
                ((x_mon_e, pm_u[1]), (pm_u[0], pm_u[1]), "metal3"),
            ], width=0.32)
            pins_u.append(("pll_mon_5g", nm_u, pm_u[2]))
        expected_nets.append((f"pll_{nm_u}", pins_u))

    p_ss_cpa, p_cp_en = sspd.port_world("cp_active"), cp.port_world("cp_en")
    y_cpen_ch, y_cpen_f = grid(cp.y + cp.h + 1.75), grid(cp.y + 6.40)
    route_poly(rects, p_ss_cpa, (357.8, y_cpen_f, "metal2"), [
        ((p_ss_cpa[0], p_ss_cpa[1]), (304.8, p_ss_cpa[1]), "metal3"),
        ((304.8, p_ss_cpa[1]), (304.8, y_cpen_ch), "metal4"),
        ((304.8, y_cpen_ch), (359.0, y_cpen_ch), "metal3"),
        ((359.0, y_cpen_ch), (359.0, y_cpen_f), "metal4"),
        ((359.0, y_cpen_f), (357.8, y_cpen_f), "metal3"),
    ], width=0.32)
    b4g.add_wire_rect(rects, "metal2", [(357.8, y_cpen_f), (357.25, y_cpen_f), (357.25, p_cp_en[1]), (p_cp_en[0], p_cp_en[1])], 0.24)
    expected_nets.append(("pll_cp_en", [("sspd_5g", "cp_active", p_ss_cpa[2]), ("cp_5g_prog", "cp_en", p_cp_en[2])]))

    # `pll_ref_clk` & `pll_pfd_rst_b` (`digital_v4` West @ x=640 -> `pfd_5g_prog` + `sspd_5g`;
    # crosses cleanly ABOVE tx_qdiv2_5g<=426.6 & y_n<=430.4 at y=431.6/432.5, strictly below DEC_D/DEC_D_E>=434!)
    for idx_r, (net_nm, dig_pn, pfd_pn, sspd_pn, y_top, y_moat, x_moat, x_dig_t, x_pfd_e) in enumerate([
        ("pll_ref_clk",   "ref_clk",   "ref",   "ref",   431.6, 552.0, 385.6, 631.4, 486.0),
        ("pll_pfd_rst_b", "pfd_rst_b", "rst_b", "rst_b", 432.5, 552.8, 386.5, 632.4, 485.0),
    ]):
        pd0, pp0, ps0 = dig.port_world(dig_pn), pfd.port_world(pfd_pn), sspd.port_world(sspd_pn)
        x_mid = 434.2 - idx_r * 1.00
        route_poly(rects, pd0, ps0, [
            ((pd0[0], pd0[1]), (x_dig_t, pd0[1]), "metal3"),
            ((x_dig_t, pd0[1]), (x_dig_t, y_top), "metal4"),
            ((x_dig_t, y_top), (x_mid, y_top), "metal3"),
            ((x_mid, y_top), (x_mid, y_moat), "metal2"),
            ((x_mid, y_moat), (x_moat, y_moat), "metal3"),
            ((x_moat, y_moat), (x_moat, ps0[1]), "metal4"),
            ((x_moat, ps0[1]), (ps0[0], ps0[1]), "metal3"),
        ], width=0.32)
        route_poly(rects, (x_pfd_e, y_top, "metal3"), pp0, [
            ((x_pfd_e, y_top), (x_pfd_e, pp0[1]), "metal4"),
            ((x_pfd_e, pp0[1]), (pp0[0], pp0[1]), "metal2" if pfd_pn == "ref" else "metal4"),
        ], width=0.32)
        expected_nets.append((net_nm, [("digital_v4", dig_pn, pd0[2]), ("pfd_5g_prog", pfd_pn, pp0[2]), ("sspd_5g", sspd_pn, ps0[2])]))

    # 4-bit VCO Coarse-Band Codes (`digital_v4.vco_code[0..3]` West @ x=640 -> `lc_vco_oct.b0..b3`)
    # Route across y=636.0..638.4 (strictly ABOVE DEC_D_E <= 632 & BELOW dig North pins 644!) to x=534..536 -> drop on M2 to y=548.8!
    for idx_b in range(4):
        pd_b, pv_b = dig.port_world(f"vco_code[{idx_b}]"), vco.port_world(f"b{idx_b}")
        x_de = grid(628.6 + idx_b * 0.80)
        y_over = grid(636.0 + idx_b * 0.80)
        x_mid_b = grid(534.0 + idx_b * 0.80)
        y_m3 = grid(548.80 + idx_b * 0.75)
        x_mo = grid(382.0 + idx_b * 0.90)
        y_drop_m2 = grid(y_vco - 6.8 + idx_b * 0.80)
        y_vc_b = grid(220.85 + idx_b * 0.62)
        route_poly(rects, pd_b, (x_mo, y_drop_m2, "metal2"), [
            ((pd_b[0], pd_b[1]), (x_de, pd_b[1]), "metal3"),
            ((x_de, pd_b[1]), (x_de, y_over), "metal2"),
            ((x_de, y_over), (x_mid_b, y_over), "metal3"),
            ((x_mid_b, y_over), (x_mid_b, y_m3), "metal2"),
            ((x_mid_b, y_m3), (x_mo, y_m3), "metal3"),
            ((x_mo, y_m3), (x_mo, y_drop_m2), "metal4"),
        ], width=0.32)
        b4g.add_wire_rect(rects, "metal2", [
            (x_mo, y_drop_m2), (x_mo, y_vc_b), (pv_b[0], y_vc_b), (pv_b[0], pv_b[1])
        ], 0.24)
        expected_nets.append((f"vco_b{idx_b}", [("digital_v4", f"vco_code[{idx_b}]", pd_b[2]), ("lc_vco_oct", f"b{idx_b}", pv_b[2])]))

    # Monitor 8-bit Threshold Bus (`pll_mon_5g.{lo0..3, hi0..3}` <-> `digital_v4` North edge)
    mon_code_pairs = [(f"lo{i}", f"pll_lo_code[{i}]") for i in range(4)] + [(f"hi{i}", f"pll_hi_code[{i}]") for i in range(4)]
    y_dig_n_via = grid(dig.y + dig.h + 0.65)
    y_mon_pitch = 0.80
    for idx_m, (mp, dp) in enumerate(mon_code_pairs):
        pm0, pd1 = mon.port_world(mp), dig.port_world(dp)
        xm_v = grid(531.6 + idx_m * 0.80)
        ym_h = grid(645.25 + idx_m * y_mon_pitch)
        route_poly(rects, pm0, (pd1[0], y_dig_n_via, "metal2"), [
            ((pm0[0], pm0[1]), (xm_v, pm0[1]), "metal3"),
            ((xm_v, pm0[1]), (xm_v, ym_h), "metal4"),
            ((xm_v, ym_h), (pd1[0], ym_h), "metal3"),
            ((pd1[0], ym_h), (pd1[0], y_dig_n_via), "metal4"),
        ], width=0.32)
        b4g.add_wire_rect(rects, "metal2", [(pd1[0], y_dig_n_via), (pd1[0], pd1[1] - 0.18)], 0.16)
        expected_nets.append((f"mon_{mp}", [("pll_mon_5g", mp, pm0[2]), ("digital_v4", dp, pd1[2])]))

    # Monitor Async Flags & Clear (`pll_mon_5g.{hi, lo, late, clr_b}` <-> `digital_v4` West edge @ x=640)
    # Cross DEC_D_E cleanly ABOVE DEC_D_E (y=639.2..641.6) or at y=608 -> wait: DEC_D_E runs y=434..632,
    # so run `hi/lo/late/clr_b` cleanly ABOVE DEC_D_E at y=639.4..641.8 (strictly below y_dig_n_via=644.25!)
    for idx_f, (mp, dp, y_top_m, x_m2_v, x_w_mon) in enumerate([
        ("hi",   "hi_async",      639.40, 634.0, 408.0),
        ("lo",   "lo_async",      640.20, 634.8, 407.0),
        ("late", "pw_late_async", 641.00, 635.6, 406.0),
    ]):
        pm0, pd1 = mon.port_world(mp), dig.port_world(dp)
        y_mon_top = grid(608.00 + idx_f * 0.78)
        x_jump = grid(544.0 + idx_f * 1.00)  # Strictly East of DEC_D VDD_D M4 trunk (538.8..541.8) & mon_clr_b (542.6)!
        route_poly(rects, pm0, pd1, [
            ((pm0[0], pm0[1]), (x_w_mon, pm0[1]), "metal4"),
            ((x_w_mon, pm0[1]), (x_w_mon, y_mon_top), "metal4"),
            ((x_w_mon, y_mon_top), (x_jump, y_mon_top), "metal3"),
            ((x_jump, y_mon_top), (x_jump, y_top_m), "metal4"),
            ((x_jump, y_top_m), (x_m2_v, y_top_m), "metal3"),
            ((x_m2_v, y_top_m), (x_m2_v, pd1[1]), "metal2"),
            ((x_m2_v, pd1[1]), (pd1[0], pd1[1]), "metal3"),
        ], width=0.32)
        expected_nets.append((f"mon_{mp}", [("pll_mon_5g", mp, pm0[2]), ("digital_v4", dp, pd1[2])]))

    pm_clr, pd_clr = mon.port_world("clr_b"), dig.port_world("pll_pw_clr_b")
    route_poly(rects, pm_clr, pd_clr, [
        ((pm_clr[0], pm_clr[1]), (542.6, pm_clr[1]), "metal3"),
        ((542.6, pm_clr[1]), (542.6, 641.80), "metal4"),
        ((542.6, 641.80), (636.6, 641.80), "metal3"),
        ((636.6, 641.80), (636.6, pd_clr[1]), "metal2"),
        ((636.6, pd_clr[1]), (pd_clr[0], pd_clr[1]), "metal3"),
    ], width=0.32)
    expected_nets.append(("mon_clr_b", [("pll_mon_5g", "clr_b", pm_clr[2]), ("digital_v4", "pll_pw_clr_b", pd_clr[2])]))

    # `sspd_lock_det` (`digital_v4.pll_locked` North edge -> `sspd_5g.lock_det`)
    pd_lk, ps_lk = dig.port_world("pll_locked"), sspd.port_world("lock_det")
    ym_lk = grid(645.25 + 8 * y_mon_pitch)
    route_poly(rects, (pd_lk[0], y_dig_n_via, "metal2"), ps_lk, [
        ((pd_lk[0], y_dig_n_via), (pd_lk[0], ym_lk), "metal4"),
        ((pd_lk[0], ym_lk), (538.0, ym_lk), "metal3"),
        ((538.0, ym_lk), (538.0, 610.34), "metal4"),
        ((538.0, 610.34), (387.4, 610.34), "metal3"),
        ((387.4, 610.34), (387.4, ps_lk[1]), "metal4"),
        ((387.4, ps_lk[1]), (ps_lk[0], ps_lk[1]), "metal3"),
    ], width=0.32)
    b4g.add_wire_rect(rects, "metal2", [(pd_lk[0], y_dig_n_via), (pd_lk[0], pd_lk[1] - 0.18)], 0.16)
    expected_nets.append(("sspd_lock_det", [("digital_v4", "pll_locked", pd_lk[2]), ("sspd_5g", "lock_det", ps_lk[2])]))

    routed_metrics["pll_loop"] = {
        "cp_to_lf_vctrl_cp_um": round(vctrl_cp_wl, 1),
        "lf_to_vco_vctrl_um": round(vctrl_wl, 1),
        "div_to_pfd_fb250_um": round(fb_wl, 1),
    }

    # 3g. Complete BIAS Distribution (ultra-short direct `vbg` hop across moat into `tx_sst_v6_r2.vbg` @ (408.0, 184.325)!)
    p_vbg, p_lbg, p_txbg = bias.port_world("vbg"), ldo.port_world("bg"), tx.port_world("vbg")
    route_poly(rects, p_vbg, p_lbg, [
        ((p_vbg[0], p_vbg[1]), (p_vbg[0], 157.0), "metal3"),
        ((p_vbg[0], 157.0), (-7.5, 157.0), "metal2"),
        ((-7.5, 157.0), (-7.5, p_lbg[1]), "metal3"),
        ((-7.5, p_lbg[1]), (p_lbg[0], p_lbg[1]), "metal2"),
    ], width=0.40)
    y_vbg_ch = grid(y_vco - 1.20)
    route_poly(rects, (p_vbg[0], 157.0, "metal3"), p_txbg, [
        ((p_vbg[0], 157.0), (144.0, 157.0), "metal3"),
        ((144.0, 157.0), (144.0, y_vbg_ch), "metal4"),
        ((144.0, y_vbg_ch), (398.6, y_vbg_ch), "metal3"),
        ((398.6, y_vbg_ch), (398.6, p_txbg[1]), "metal4"),
        ((398.6, p_txbg[1]), (p_txbg[0], p_txbg[1]), "metal2"),
    ], width=0.38)
    expected_nets.append(("bias_vbg", [("bias_top_v2", "vbg", p_vbg[2]), ("ldo_kelvin", "bg", p_lbg[2]), ("tx_sst_v6_r2", "vbg", p_txbg[2])]))

    p_il0, p_lild = bias.port_world("i_ldo0"), ldo.port_world("i_ldo")
    route_poly(rects, p_il0, p_lild, [
        ((p_il0[0], p_il0[1]), (178.0, p_il0[1]), "metal2"),
        ((178.0, p_il0[1]), (178.0, -8.4), "metal4"),
        ((178.0, -8.4), (-9.5, -8.4), "metal3"),
        ((-9.5, -8.4), (-9.5, p_lild[1]), "metal3"),
        ((-9.5, p_lild[1]), (p_lild[0], p_lild[1]), "metal2"),
    ], width=0.40)
    expected_nets.append(("bias_i_ldo0", [("bias_top_v2", "i_ldo0", p_il0[2]), ("ldo_kelvin", "i_ldo", p_lild[2])]))

    p_icp, p_cpib = bias.port_world("icp"), cp.port_world("ibias")
    y_icp_ch = grid(lf.y - 5.5)
    route_poly(rects, p_icp, p_cpib, [
        ((p_icp[0], p_icp[1]), (177.2, p_icp[1]), "metal2"),
        ((177.2, p_icp[1]), (177.2, y_icp_ch), "metal4"),
        ((177.2, y_icp_ch), (p_cpib[0], y_icp_ch), "metal3"),
        ((p_cpib[0], y_icp_ch), (p_cpib[0], p_cpib[1]), "metal4"),
    ], width=0.38)
    expected_nets.append(("bias_cp_ibias", [("bias_top_v2", "icp", p_icp[2]), ("cp_5g_prog", "ibias", p_cpib[2])]))

    p_il1, p_ssib = bias.port_world("i_ldo1"), sspd.port_world("ibias")
    y_ssib_ch = grid(lf.y - 4.0)
    route_poly(rects, p_il1, p_ssib, [
        ((p_il1[0], p_il1[1]), (179.0, p_il1[1]), "metal2"),
        ((179.0, p_il1[1]), (179.0, y_ssib_ch), "metal4"),
        ((179.0, y_ssib_ch), (296.8, y_ssib_ch), "metal3"),
        ((296.8, y_ssib_ch), (296.8, p_ssib[1]), "metal4"),
        ((296.8, p_ssib[1]), (p_ssib[0], p_ssib[1]), "metal3"),
    ], width=0.36)
    expected_nets.append(("bias_sspd_ibias", [("bias_top_v2", "i_ldo1", p_il1[2]), ("sspd_5g", "ibias", p_ssib[2])]))

    p_icml, p_ckib = bias.port_world("icml"), clk.port_world("ibias")
    y_icml_ch = grid(lf.y - 7.0)
    route_poly(rects, p_icml, p_ckib, [
        ((p_icml[0], p_icml[1]), (189.2, p_icml[1]), "metal2"),
        ((189.2, p_icml[1]), (189.2, y_icml_ch), "metal4"),
        ((189.2, y_icml_ch), (401.6, y_icml_ch), "metal3"),
        ((401.6, y_icml_ch), (401.6, 304.0), "metal4"),
        ((401.6, 304.0), (p_ckib[0], 304.0), "metal3"),
        ((p_ckib[0], 304.0), (p_ckib[0], p_ckib[1]), "metal4"),
    ], width=0.40)
    expected_nets.append(("bias_icml", [("bias_top_v2", "icml", p_icml[2]), ("clk_host_5g", "ibias", p_ckib[2])]))

    # Route bias_ictle & bias_vcm vertically on M4 strictly West of esd_clamp_rx (x=916, 918 in DEC_RX_S..clamp gap 910..922),
    # then East on M3 at y=60.45/61.20 (0.75 um pitch >=0.33 gap; via34 M4 pads end at <=61.45, >=0.55 um clear below rx_top_5g internal M4 @ 62.0!)
    p_ict, p_rxct = bias.port_world("ictle"), rx.port_world("ibias_ctle")
    route_poly(rects, p_ict, (p_rxct[0], 60.45, "metal4"), [
        ((p_ict[0], p_ict[1]), (181.2, p_ict[1]), "metal2"),
        ((181.2, p_ict[1]), (181.2, -5.6), "metal4"),
        ((181.2, -5.6), (916.0, -5.6), "metal3"),
        ((916.0, -5.6), (916.0, 60.45), "metal4"),
        ((916.0, 60.45), (p_rxct[0], 60.45), "metal3"),
    ], width=0.34)
    b4g.add_wire_rect(rects, "metal4", [(p_rxct[0], 60.45), (p_rxct[0], p_rxct[1])], 0.30)
    expected_nets.append(("bias_ictle", [("bias_top_v2", "ictle", p_ict[2]), ("rx_top_5g", "ibias_ctle", p_rxct[2])]))

    p_vcm, p_rxcm = bias.port_world("vcm"), rx.port_world("vcm_ref")
    route_poly(rects, p_vcm, (p_rxcm[0], 61.20, "metal4"), [
        ((p_vcm[0], p_vcm[1]), (p_vcm[0], -7.0), "metal4"),
        ((p_vcm[0], -7.0), (918.0, -7.0), "metal3"),
        ((918.0, -7.0), (918.0, 61.20), "metal4"),
        ((918.0, 61.20), (p_rxcm[0], 61.20), "metal3"),
    ], width=0.34)
    b4g.add_wire_rect(rects, "metal4", [(p_rxcm[0], 61.20), (p_rxcm[0], p_rxcm[1])], 0.30)
    expected_nets.append(("bias_vcm", [("bias_top_v2", "vcm", p_vcm[2]), ("rx_top_5g", "vcm_ref", p_rxcm[2])]))

    # 3h. 24-bit RX PI Control (`digital_v4` West @ x=640 -> `rx_top_5g` South `a0..7, b0..7, f0..7`, ZERO overlap over tx_sst_v6_r2!)
    pi_ctrl_wl = 0.0
    pi_pairs = (
        [(f"rx_select_a[{i}]", f"a{i}") for i in range(8)]
        + [(f"rx_select_b[{i}]", f"b{i}") for i in range(8)]
        + [(f"rx_fine_b[{i}]", f"f{i}") for i in range(8)]
    )
    for idx, (dp, rp) in enumerate(pi_pairs):
        p0, p1 = dig.port_world(dp), rx.port_world(rp)
        y_s = grid(39.4 + idx * 0.88)
        # All 24 tracks stay strictly ABOVE tx_sst_v6_r2 (y<=273.38) & BELOW digital_v4 (y>=290.0) on M2 (`0.22 um`),
        # while M3 horizontal stubs strictly use `0.32 um >= met3.1 (0.30 um)`!
        x_w = grid(616.6 + idx * 0.49)
        x_e = grid(697.6 + idx * 0.49)
        y_m = grid(274.20 + idx * 0.56)
        pts = [(p0[0], p0[1]), (x_w, p0[1]), (x_w, y_m), (x_e, y_m), (x_e, y_s), (p1[0], y_s), (p1[0], p1[1])]
        add_layer_hop(rects, p0[0], p0[1], p0[2], "metal3")
        b4g.add_wire_rect(rects, "metal3", [(p0[0], p0[1]), (x_w, p0[1])], 0.32)
        add_layer_hop(rects, x_w, p0[1], "metal3", "metal2")
        b4g.add_wire_rect(rects, "metal2", [(x_w, p0[1]), (x_w, y_m), (x_e, y_m), (x_e, y_s)], 0.22)
        add_layer_hop(rects, x_e, y_s, "metal2", "metal3")
        b4g.add_wire_rect(rects, "metal3", [(x_e, y_s), (p1[0], y_s)], 0.32)
        add_layer_hop(rects, p1[0], y_s, "metal3", "metal2")
        b4g.add_wire_rect(rects, "metal2", [(p1[0], y_s), (p1[0], p1[1])], 0.22)
        add_layer_hop(rects, p1[0], p1[1], "metal2", p1[2])
        wl = sum(abs(b[0] - a[0]) + abs(b[1] - a[1]) for a, b in zip(pts[:-1], pts[1:]))
        pi_ctrl_wl += wl
        if idx in (0, 8, 16, 23):
            routed_lines_plot.append(("rx_pi_ctrl", "#17becf", pts))
        expected_nets.append((f"pi_{rp}", [("digital_v4", dp, p0[2]), ("rx_top_5g", rp, p1[2])]))
    routed_metrics["rx_pi_ctrl_24b"] = {
        "nets": 24, "total_wl_um": round(pi_ctrl_wl, 1), "avg_wl_um": round(pi_ctrl_wl / 24.0, 1),
    }

    # 3i. Cleanly Export ALL Static Config / Trim / TX Swing & EI / Observation Ports!
    def export_stub(inst_obj: MacroMeta, pname: str, top_lbl: str, dx: float, dy: float, out_lyr: str) -> None:
        px0, py0, l0 = inst_obj.port_world(pname)
        px1, py1 = grid(px0 + dx), grid(py0 + dy)
        add_layer_hop(rects, px0, py0, l0, out_lyr)
        b4g.add_wire_rect(rects, out_lyr, [(px0, py0), (px1, py1)], 0.36)
        labels.append((out_lyr, u(px1 - 0.18), u(py1 - 0.18), u(px1 + 0.18), u(py1 + 0.18), top_lbl, len(labels) + 1))

    export_stub(lf,   "rz_sel0",      "RZ_SEL0",       0.0, -3.5, "metal4")
    export_stub(lf,   "rz_sel1",      "RZ_SEL1",       0.0, -3.5, "metal4")
    export_stub(cp,   "icp_sel0",     "ICP_SEL0",      0.0, -2.8, "metal4")
    export_stub(cp,   "icp_sel1",     "ICP_SEL1",      0.0, -2.8, "metal4")
    export_stub(pfd,  "dly_sel0",     "DLY_SEL0",      0.0, -2.0, "metal4")
    export_stub(pfd,  "dly_sel1",     "DLY_SEL1",      0.0, -2.0, "metal4")
    export_stub(sspd, "sspd_mode_en", "SSPD_MODE_EN",  2.2,  0.0, "metal3")
    export_stub(sspd, "vctrl_ok",     "SSPD_VCTRL_OK", 2.2,  0.0, "metal3")
    export_stub(sspd, "sspd_active",  "SSPD_ACTIVE",  -2.2,  0.0, "metal3")
    export_stub(dig,  "cp_en",        "DIG_CP_EN",    -2.2,  0.0, "metal3")
    export_stub(mon,  "ibh",          "MON_IBH",       0.0,  1.2, "metal4")
    export_stub(mon,  "ihi",          "MON_IHI",       0.0,  1.2, "metal4")
    export_stub(mon,  "ibl",          "MON_IBL",       0.0,  1.2, "metal4")
    export_stub(mon,  "ilo",          "MON_ILO",       0.0,  1.2, "metal4")
    # NEW TX v6 R2 static swing & electrical-idle pins!
    export_stub(tx,   "sw0",          "TX_SW0",        0.0,  3.0, "metal3")
    export_stub(tx,   "sw1",          "TX_SW1",        0.0,  3.0, "metal3")
    export_stub(tx,   "tx_ei",        "TX_EI",         0.0, -2.5, "metal3")

    # 3j. NEW 90-Degree Orthogonal Custom 5G HS I/O Connections (Mirror-Symmetric TX South & RX East!)
    #     - TX: tx_sst_v6_r2.{pad_p, pad_n} -> wide 2.4 um M4 symmetric fanout -> io_tx_p.core & io_tx_n.core!
    p_txp, p_iotxp = tx.port_world("pad_p"), io_tx_p.port_world("core")
    p_txn, p_iotxn = tx.port_world("pad_n"), io_tx_n.port_world("core")
    b4g.add_wire_rect(rects, "metal4", [(p_txp[0], p_txp[1]), (p_txp[0], -3.5), (p_iotxp[0], -3.5), (p_iotxp[0], p_iotxp[1])], 2.40)
    b4g.add_wire_rect(rects, "metal4", [(p_txn[0], p_txn[1]), (p_txn[0], -3.5), (p_iotxn[0], -3.5), (p_iotxn[0], p_iotxn[1])], 2.40)
    routed_lines_plot.append(("hs_io_tx", "#e31a1c", [(p_txp[0], p_txp[1]), (p_txp[0], -3.5), (p_iotxp[0], -3.5), (p_iotxp[0], p_iotxp[1])]))
    routed_lines_plot.append(("hs_io_tx", "#e31a1c", [(p_txn[0], p_txn[1]), (p_txn[0], -3.5), (p_iotxn[0], -3.5), (p_iotxn[0], p_iotxn[1])]))
    expected_nets.append(("hs_tx_p", [("tx_sst_v6_r2", "pad_p", p_txp[2]), ("io_tx_p", "core", p_iotxp[2])]))
    expected_nets.append(("hs_tx_n", [("tx_sst_v6_r2", "pad_n", p_txn[2]), ("io_tx_n", "core", p_iotxn[2])]))

    #     - RX: rx_top_5g.{rxn, rxp} -> 1.8 um M4 symmetric fanout -> io_rx_n.core & io_rx_p.core!
    p_rxn, p_iorxn = rx.port_world("rxn"), io_rx_n.port_world("core")
    p_rxp, p_iorxp = rx.port_world("rxp"), io_rx_p.port_world("core")
    for p_src, p_dst, x_t, n_nm, p_nm, i_nm in (
        (p_rxn, p_iorxn, core_w + 26.0, "hs_rx_n", "rxn", "io_rx_n"),
        (p_rxp, p_iorxp, core_w + 26.0, "hs_rx_p", "rxp", "io_rx_p"),
    ):
        # Exit rx_top_5g M5 East to core_w+3.0 -> via4 to M4 -> cross East VSS & VDD_RX M5 on M4 cleanly!
        # Keep rxp/rxn strictly clear of VDD_RX M4 bridge (y=114..150, x=core_w-3..core_w+38) & io_rx vdd bridge (y=97..111, x=core_w+28..55)!
        # Route rxn South at x=core_w+3.0 down to y=71.0 (strictly clear of VDD_RX M4 >= 114 & io_rx vdd >= 97!) -> straight East to io_rx_n.core!
        # Route rxp East at y=108.28? Wait: io_rx vdd M4 sits at y=97..111, x=core_w+28..55, and VDD_RX M4 sits at y=114..150, x=core_w-3..core_w+38!
        # So hop rxp on M5? No, East VSS is M5 at core_w+7..23! Hop rxp on M3 (`y=137`, or `y=112.5`!) UNDER BOTH M4 & M5, OR shift rxp via34 cleanly!
        pass

    # Clean ZERO-COLLISION RX_N and RX_P routes to io_rx_n.core (1077.5, 71.0) & io_rx_p.core (1077.5, 137.0):
    # 1) RX_N: M5 East to core_w+3.0 (1035.0) -> via4 to M4 -> South to y=71.0 -> straight East on M4 to io_rx_n.core (1077.5, 71.0)!
    #    Check M4 clearance: VDD_RX M4 is y=114..150 (>42 um North!), io_rx vdd M4 is y=97..111 (>25 um North!), io_rx vss M4 is y=12..20 (>50 um South!)
    b4g.add_wire_rect(rects, "metal5", [(p_rxn[0], p_rxn[1]), (core_w + 3.0, p_rxn[1])], 1.80)
    b4g.add_via_45_array(rects, core_w + 3.0, p_rxn[1], 1, 1)
    b4g.add_wire_rect(rects, "metal4", [(core_w + 3.0, p_rxn[1]), (core_w + 3.0, p_iorxn[1]), (p_iorxn[0], p_iorxn[1])], 1.80)
    routed_lines_plot.append(("hs_io_rx", "#006d2c", [(p_rxn[0], p_rxn[1]), (core_w + 3.0, p_rxn[1]), (core_w + 3.0, p_iorxn[1]), (p_iorxn[0], p_iorxn[1])]))
    expected_nets.append(("hs_rx_n", [("rx_top_5g", "rxn", p_rxn[2]), ("io_rx_n", "core", p_iorxn[2])]))

    # 2) RX_P: M5 East to core_w+3.0 (1035.0, y=108.28) -> via4 + via34 to 1.80 um M3 -> North to y=137.0 ->
    #    straight East on M3 (passes cleanly UNDER VDD_RX M4 @ y=114..150 AND East VSS/VDD_RX M5!) -> via34 at core_w+42.0 -> M4 into io_rx_p.core (1077.5, 137.0)!
    b4g.add_wire_rect(rects, "metal5", [(p_rxp[0], p_rxp[1]), (core_w + 3.0, p_rxp[1])], 1.80)
    b4g.add_via_45_array(rects, core_w + 3.0, p_rxp[1], 1, 1)
    add_via_34_array(rects, core_w + 3.0, p_rxp[1], 2, 2, pitch=0.80)
    b4g.add_wire_rect(rects, "metal3", [(core_w + 3.0, p_rxp[1]), (core_w + 3.0, p_iorxp[1]), (core_w + 42.0, p_iorxp[1])], 1.80)
    add_via_34_array(rects, core_w + 42.0, p_iorxp[1], 2, 2, pitch=0.80)
    b4g.add_wire_rect(rects, "metal4", [(core_w + 42.0, p_iorxp[1]), (p_iorxp[0], p_iorxp[1])], 1.80)
    routed_lines_plot.append(("hs_io_rx", "#006d2c", [(p_rxp[0], p_rxp[1]), (core_w + 3.0, p_rxp[1]), (core_w + 3.0, p_iorxp[1]), (p_iorxp[0], p_iorxp[1])]))
    expected_nets.append(("hs_rx_p", [("rx_top_5g", "rxp", p_rxp[2]), ("io_rx_p", "core", p_iorxp[2])]))

    # Top-level High-Speed Bondpad Ports directly on the 60x60 octagonal M5 pads of the 4 HS I/O cells!
    for io_m, pad_lbl in ((io_tx_p, "TX_PAD_P"), (io_tx_n, "TX_PAD_N"), (io_rx_n, "RX_IN_N"), (io_rx_p, "RX_IN_P")):
        px_p, py_p, lyr_p = io_m.port_world("pad")
        add_box(rects, "metal5", px_p - 2.0, py_p - 2.0, px_p + 2.0, py_p + 2.0)
        labels.append((lyr_p, u(px_p - 1.2), u(py_p - 1.2), u(px_p + 1.2), u(py_p + 1.2), pad_lbl, len(labels) + 1))

    # Top-level power perimeter labels (5 distributed GSSG VSS landing ports: W + SW-TX + SE-TX/RX + E-RX + N, plus 7 VDD domains!)
    for lyr, px_l, py_l, nm in [
        ("metal5", -14.0, 300.0, "VSS"),
        ("metal5", 392.0, -14.0, "VSS"),
        ("metal5", 692.0, -14.0, "VSS"),
        ("metal5", core_w + 15.0, 84.0, "VSS"),
        ("metal5", 460.0, core_h + 14.0, "VSS"),
        ("metal5", -33.0, core_h - 110.0, "VDD_HV33"),
        ("metal5", -33.0, 300.0, "VDD_BIAS"),
        ("metal5", -33.0, 60.0, "VDD_Q"),
        ("metal5", 460.0, core_h + 33.0, "VDD_A"),
        ("metal5", 760.0, core_h + 33.0, "VDD_D"),
        ("metal5", core_w + 33.0, 132.0, "VDD_RX"),
        ("metal5", 520.0, -33.0, "VDD_TX"),
    ]:
        labels.append((lyr, u(px_l - 1.0), u(py_l - 1.0), u(px_l + 1.0), u(py_l + 1.0), nm, len(labels) + 1))

    # 4. Write hierarchical Magic `.mag` file
    mag_lines = ["magic", "tech sky130A", "magscale 1 2", "timestamp 0"]
    for lyr in sorted(rects.keys()):
        mag_lines.append(f"<< {lyr} >>")
        for x1i, y1i, x2i, y2i in rects[lyr]:
            if x2i > x1i and y2i > y1i:
                mag_lines.append(f"rect {x1i} {y1i} {x2i} {y2i}")
    mag_lines.extend(uses)
    mag_lines.append("<< labels >>")
    for lyr, x1i, y1i, x2i, y2i, nm, pnum in labels:
        mag_lines.append(f"rlabel {lyr} {x1i} {y1i} {x2i} {y2i} 0 {nm}")
        if pnum is not None:
            mag_lines.append(f"port {pnum} nsew")
    mag_lines.append("<< end >>")
    top_mag = work / f"{top_name}.mag"
    top_mag.write_text("\n".join(mag_lines) + "\n")

    # 4b. Instant Python Union-Find connectivity, 8-domain power isolation, 20-macro power & spacing audit!
    top_audit = audit_top_connectivity_v3(rects, macros, decap_placements, core_w, core_h, expected_nets)

    # 5. Compute KPIs & Render True-Scale Floorplan PNG
    core_area = core_w * core_h
    core_macros = [m for m in macros if m.x >= 0 and m.x + m.w <= core_w + 1 and m.y >= -2 and m.y + m.h <= core_h + 1]
    active_core_area = sum(m.w * m.h for m in core_macros)
    io_esd_area = sum(m.w * m.h for m in macros if m not in core_macros)
    decap_area = sum(d.w * d.h for d in decaps)
    tot_tiles_dir = sum(v["direct"] for v in tile_counts.values())
    tot_tiles_dmp = sum(v["damped"] for v in tile_counts.values())
    tot_tiles_hv = sum(v["hv33"] for v in tile_counts.values())
    tot_tiles_hvd = sum(v["hv33_damped"] for v in tile_counts.values())
    tot_tiles = tot_tiles_dir + tot_tiles_dmp + tot_tiles_hv + tot_tiles_hvd
    tot_top_cap_pf = round(sum(v["cap_pf"] for v in tile_counts.values()), 2)

    fig, ax = plt.subplots(figsize=(15.5, 11.8), dpi=160)
    ax.set_facecolor("#fafafa")
    ax.add_patch(Rectangle((0, 0), core_w, core_h, fill=False, edgecolor="#111", lw=2.2, zorder=10))
    ax.plot([-14, core_w + 14, core_w + 14, -14, -14], [-14, -14, core_h + 14, core_h + 14, y_slit_hi], color="#7f5539", lw=4.0, alpha=0.60, zorder=1)
    ax.plot([-14, -14], [-14, y_slit_lo], color="#7f5539", lw=4.0, alpha=0.60, zorder=1)
    ax.annotate("50µm NW\nEM Slit", xy=(-14, 0.5 * (y_slit_lo + y_slit_hi)), xytext=(-48, 0.5 * (y_slit_lo + y_slit_hi)),
                ha="right", va="center", fontsize=6.8, fontweight="bold", color="#b91c1c",
                arrowprops=dict(arrowstyle="->", color="#b91c1c", lw=1.2), zorder=12)

    dom_rails = [
        ("VDD_HV33", "#e66101", [(-33, 440), (-33, core_h + 33), (376, core_h + 33)]),
        ("VDD_BIAS", "#b35806", [(-33, 172), (-33, 420)]),
        ("VDD_Q",    "#d7191c", [(-33, 152), (-33, -33), (382, -33)]),
        ("VDD_A",    "#7b3294", [(400, core_h + 33), (530, core_h + 33)]),
        ("VDD_D",    "#2b83ba", [(548, core_h + 33), (core_w + 33, core_h + 33), (core_w + 33, 278)]),
        ("VDD_RX",   "#1b7837", [(700, -33), (core_w + 33, -33), (core_w + 33, 258)]),
        ("VDD_TX",   "#d95f02", [(438, -33), (686, -33)]),
    ]
    for _, dcol, dpts in dom_rails:
        ax.plot([p[0] for p in dpts], [p[1] for p in dpts], color=dcol, lw=4.2, alpha=0.75, zorder=2)

    ax.add_patch(Rectangle((384, 4), 16, core_h - 8, facecolor="#e0e0e0", edgecolor="#555", hatch="///", alpha=0.65, zorder=2))
    ax.text(392, core_h * 0.5, "Dual P+ Guard Moat (0 mA DC)", rotation=90, ha="center", va="center", fontsize=7.6, fontweight="bold", color="#333", zorder=3)

    for dp in decap_placements:
        ax.add_patch(Rectangle((dp["x"], dp["y"]), dp["w"], dp["h"], facecolor="#e5f5e0", edgecolor="#31a354", lw=1.1, hatch="...", alpha=0.85, zorder=2))
        rot = 90 if dp["h"] > 2.2 * dp["w"] else 0
        if dp["hv33"] or dp["hv33_damped"]:
            lbl = f"{dp['name']}\n{dp['hv33']}H+16Ω+{dp['hv33_damped']}Hd\n({dp['cap_pf']:.1f}pF)"
        else:
            lbl = f"{dp['name']}\n{dp['direct']}D+{dp['damped']}R ({dp['cap_pf']:.1f}pF)"
        fs_d = 5.2 if dp["w"] < 30 else 5.8
        ax.text(dp["x"] + 0.5 * dp["w"], dp["y"] + 0.5 * dp["h"], lbl, ha="center", va="center",
                fontsize=fs_d, color="#005a32", fontweight="bold", rotation=rot, zorder=4,
                bbox=dict(boxstyle="round,pad=0.10", fc="#f4fbf2", ec="none", alpha=0.88))

    coil_n_keep = round(y_vss_vco_lo - (y_vco + 247.0), 1)
    coil_s_keep = round((y_vco + 19.0) - (lf.y + lf.h), 1)
    for m in macros:
        ax.add_patch(Rectangle((m.x, m.y), m.w, m.h, facecolor=m.color, edgecolor="#222", lw=1.3, alpha=0.92, zorder=3))
        rot = 90 if m.h > 2.2 * m.w else 0
        if m.inst == "lc_vco_oct":
            ax.plot([m.x + 255, m.x + 255], [m.y, m.y + m.h], ls="--", color="#8b0000", lw=1.2, zorder=4)
            ax.text(m.x + 125, m.y + 0.5 * m.h,
                    f"Octagonal 2.5 nH LC Coil\n({coil_n_keep:.0f}µm N / {coil_s_keep:.0f}µm S Halo\nOpen-Loop M5 VSS!)",
                    ha="center", va="center", fontsize=8.0, color="#8b0000", fontweight="bold", zorder=5,
                    bbox=dict(boxstyle="round,pad=0.25", fc="#fff4f4", ec="#b2182b", ls="--"))
            ax.text(m.x + 313, m.y + 0.5 * m.h, "VCO Core\n& /2 I/Q\n(R90 -> E)", ha="center", va="center",
                    fontsize=7.6, color="#111", fontweight="bold", zorder=5)
        elif m.inst == "tx_sst_v6_r2":
            ax.plot([m.x + 46.0, m.x + 46.0], [m.y, m.y + m.h], ls="--", color="#994f00", lw=1.2, zorder=4)
            ax.text(m.x + 23.0, m.y + 0.5 * m.h, "6×1 MIM\n28pF Strip\nVDRV LDO", rotation=90, ha="center", va="center",
                    fontsize=6.8, fontweight="bold", color="#7c2d12", zorder=5)
            ax.text(m.x + 166.0, m.y + 0.5 * m.h,
                    f"tx_sst_v6_r2 (Full-Swing 1Vppd)\n({m.w:.1f}×{m.h:.1f}, {m.orient})\n30 TG Slices + Ser16 + FFE + EI",
                    ha="center", va="center", fontsize=7.6, fontweight="bold", color="#111", zorder=5)
        else:
            lbl = f"{m.inst}\n({m.w:.0f}×{m.h:.0f}, {m.orient})" if m.w * m.h > 4500 else f"{m.inst}\n({m.orient})"
            fs = 8.0 if m.w * m.h > 25000 else (6.2 if m.w * m.h > 2000 else 5.3)
            ax.text(m.x + 0.5 * m.w, m.y + 0.5 * m.h, lbl, ha="center", va="center",
                    fontsize=fs, fontweight="bold", rotation=rot, zorder=5)

    legend_map = {
        "rx_data":      ("#1f77b4", "RX Data/Edge 33b (312.5M)"),
        "tx_data":      ("#2ca02c", "TX Data/Clk 17b (312.5M)"),
        "clk_2p5g_cml": ("#d62728", "2.5G CML I/Q (VCO->Host+SSPD)"),
        "clk_2p5g_rx":  ("#9467bd", "2.5G CMOS I/Q (Host->RX)"),
        "clk_1p25g_tx": ("#ff7f0e", "1.25G 4-Ph (QDiv2->TX v6 R2)"),
        "pll_vctrl":    ("#e377c2", "PLL Vctrl (LF->VCO+Mon)"),
        "pll_fb250":    ("#8c564b", "PLL FB250 (East-Only -23dB EM)"),
        "rx_pi_ctrl":   ("#17becf", "RX PI Ctrl 24b (3L M2/M3/M4)"),
        "hs_io_tx":     ("#e31a1c", "5G TX_P/N -> HS I/O T-Coil"),
        "hs_io_rx":     ("#006d2c", "5G RX_P/N -> HS I/O T-Coil (90°)"),
    }
    seen_leg: set[str] = set()
    for grp, col, pts in routed_lines_plot:
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        lw = 2.0 if "hs_io" in grp else (1.5 if "clk" in grp or "pll" in grp else 0.75)
        lbl = legend_map[grp][1] if (grp in legend_map and grp not in seen_leg) else None
        if lbl:
            seen_leg.add(grp)
        ax.plot(xs, ys, color=col, lw=lw, alpha=0.88, label=lbl, zorder=8)
    ax.legend(loc="upper center", bbox_to_anchor=(0.48, -0.06), fontsize=7.8, framealpha=0.95, ncol=5)

    ax.annotate("TX_PAD_P / TX_PAD_N\n(SOUTH 78µm GSSG, 2kV ESD + T-Coil)", xy=(517, -225), xytext=(517, -262),
                ha="center", fontsize=8.4, fontweight="bold", color="#b2182b",
                arrowprops=dict(arrowstyle="->", color="#b2182b", lw=1.8))
    ax.annotate("RX_IN_P / RX_IN_N\n(EAST 78µm GSSG\n90° Orthogonal!)", xy=(core_w + 226, 104), xytext=(core_w + 265, 104),
                va="center", fontsize=8.3, fontweight="bold", color="#006d2c",
                arrowprops=dict(arrowstyle="->", color="#006d2c", lw=1.8))

    ax.set_xlim(-110, core_w + 355)
    ax.set_ylim(-285, core_h + 60)
    ax.set_aspect("equal")
    ax.set_xlabel("X (µm)")
    ax.set_ylabel("Y (µm)")
    ax.set_title(
        f"5G SerDes Chip-Top v3 (`serdes_5g_top_v3_pdk`): Core {core_w:.0f}×{core_h:.0f} µm = {core_area/1e6:.4f} mm² (+10.3% vs v2_roomy) | "
        f"20 Macros (TX v6 R2 1Vppd + 4× 5G HS I/O + 2× 1.8V ESD Clamps) | {tot_tiles} Decap v2 ({tot_top_cap_pf:.1f}+28 pF) | RX Crossings = {rx_crossings}",
        fontsize=8.9, fontweight="bold",
    )
    ax.grid(True, alpha=0.2)
    out_png = work / "serdes_5g_chip_top_v3_fullswing_io.png"
    fig.savefig(out_png, dpi=160, bbox_inches="tight", pad_inches=0.18)
    plt.close(fig)

    # 6. Real Magic Full-Rule DRC (`--drc`), Merged GDSII (`--gds`) & Hierarchical `ext2spice lvs` (`--extract`)
    magic_verify: dict | None = None
    if run_drc or run_extract or export_gds:
        tcl = work / "_verify_top_5g_v3.tcl"
        cmds = [
            "drc off",
            f"cd {work}",
            f"addpath {work}",
            f"load {top_name}",
            "select top cell",
            'puts "TOP_BOX [box values]"',
        ]
        if run_drc:
            cmds += [
                "drc on",
                "drc style drc(full)",
                "drc check",
                "drc catchup",
                'puts "TOP_DRC_TOTAL [drc list count total]"',
                'foreach {why boxes} [drc listall why] { puts "TOP_DRC_RULE [llength $boxes] | $why" }',
            ]
        if export_gds:
            cmds += [
                "drc off",
                "gds noduplicates true",
                f"gds write {top_name}.gds",
                'puts "TOP_GDS_OK"',
            ]
        if run_extract:
            cmds += [
                "drc off",
                "extract all",
                "ext2spice lvs",
                f"ext2spice -o {top_name}_lvs.spice",
                'puts "TOP_EXT2SPICE_OK"',
            ]
        cmds.append("quit -noprompt")
        tcl.write_text("\n".join(cmds) + "\n")
        tm0 = time.time()
        res = mu.run_magic(tcl, cwd=work)
        (work / "magic_top_5g_v3.log").write_text(res.log)
        assert "contained format error" not in res.log, f"Magic format error! See {work / 'magic_top_5g_v3.log'}"
        m_drc = re.search(r"TOP_DRC_TOTAL (\d+)", res.log)
        drc_total = int(m_drc.group(1)) if m_drc else None
        drc_rules = [{"count": int(m.group(1)), "rule": m.group(2).strip()}
                     for m in re.finditer(r"TOP_DRC_RULE (\d+) \| (.+)", res.log)]
        ext_ok = "TOP_EXT2SPICE_OK" in res.log and (work / f"{top_name}_lvs.spice").exists()
        hier_ok = None
        must_conn_res = {}
        must_diff_res = {}
        vco_internal_audit = {}
        if ext_ok:
            joined: list[str] = []
            for raw_ln in (work / f"{top_name}_lvs.spice").read_text().splitlines():
                s_ln = raw_ln.strip()
                if not s_ln or s_ln.startswith("*"):
                    continue
                if s_ln.startswith("+") and joined:
                    joined[-1] += " " + s_ln[1:].strip()
                else:
                    joined.append(s_ln)
            sub_ports: dict[str, list[str]] = {}
            sub_insts: dict[str, dict[str, dict[str, str]]] = defaultdict(dict)
            cur_sub: str | None = None
            for ln in joined:
                low = ln.lower()
                if low.startswith(".subckt "):
                    toks = ln.split()
                    cur_sub = toks[1]
                    sub_ports[cur_sub] = toks[2:]
                elif low.startswith(".ends"):
                    cur_sub = None
                elif cur_sub is not None and ln.startswith("X"):
                    toks = ln.split()
                    inst, cell, nets = toks[0][1:], toks[-1], toks[1:-1]
                    pnames = sub_ports.get(cell, [])
                    if len(pnames) == len(nets):
                        sub_insts[cur_sub][inst] = dict(zip(pnames, nets))
            inst_nets = sub_insts.get(top_name, {})

            def gnet(inst: str, port: str) -> str | None:
                return inst_nets.get(inst, {}).get(port)

            vco_sub = sub_insts.get("vco5g_lc_div2_oct_pdk", {})
            act0_nets, ind0_nets = vco_sub.get("act0", {}), vco_sub.get("ind0", {})
            act0_vdd, act0_vss, ind0_sub = act0_nets.get("vdd"), act0_nets.get("vss"), ind0_nets.get("sub")
            vco_vdd_ok = bool(act0_vdd and act0_vss and act0_vdd == "vdd" and act0_vss == "vss" and act0_vdd != act0_vss)
            vco_ind_sub_ok = bool((ind0_sub is None) or (ind0_sub == "vss"))
            vco_internal_audit = {
                "act0_vdd": act0_vdd, "act0_vss": act0_vss, "ind0_sub": ind0_sub,
                "vco_guard_ring_unshorted_ok": bool(vco_vdd_ok and vco_ind_sub_ok),
            }

            conn_checks = [
                ("rx_wclk",     ("rx_top_5g", "wclk"),         ("digital_v4", "rx_word_clk")),
                ("rx_wd0",      ("rx_top_5g", "wd0"),          ("digital_v4", "rx_phys[0]")),
                ("rx_we15",     ("rx_top_5g", "we15"),         ("digital_v4", "rx_phys[31]")),
                ("tx_clk",      ("tx_sst_v6_r2", "clk250_out"), ("digital_v4", "tx_word_clk")),
                ("tx_d0",       ("tx_sst_v6_r2", "din0"),      ("digital_v4", "tx_capture_data[0]")),
                ("tx_d15",      ("tx_sst_v6_r2", "din15"),     ("digital_v4", "tx_capture_data[15]")),
                ("hs_tx_p",     ("tx_sst_v6_r2", "pad_p"),     ("io_tx_p", "pad")),
                ("hs_tx_n",     ("tx_sst_v6_r2", "pad_n"),     ("io_tx_n", "pad")),
                ("hs_rx_n",     ("rx_top_5g", "rxn"),          ("io_rx_n", "pad")),
                ("hs_rx_p",     ("rx_top_5g", "rxp"),          ("io_rx_p", "pad")),
                ("vco_ip",      ("lc_vco_oct", "ip"),          ("clk_host_5g", "ip")),
                ("vco_ip_sspd", ("lc_vco_oct", "ip"),          ("sspd_5g", "clkp")),
                ("vco_in_sspd", ("lc_vco_oct", "in"),          ("sspd_5g", "clkn")),
                ("vco_qp",      ("lc_vco_oct", "qp"),          ("clk_host_5g", "qp")),
                ("rx_ip",       ("clk_host_5g", "ic_p"),       ("rx_top_5g", "ip")),
                ("div_cp",      ("clk_host_5g", "ic_p"),       ("div_ab_5g_v2", "clkp")),
                ("tq_dp",       ("clk_host_5g", "ic_p"),       ("tx_qdiv2_5g", "dp")),
                ("tx_phi0",     ("tx_qdiv2_5g", "ckd0"),       ("tx_sst_v6_r2", "phi0")),
                ("tx_phi270",   ("tx_qdiv2_5g", "ckd3"),       ("tx_sst_v6_r2", "phi270")),
                ("vctrl_vco",   ("lf_5g_prog", "vctrl"),       ("lc_vco_oct", "vctrl")),
                ("vctrl_mon",   ("lf_5g_prog", "vctrl"),       ("pll_mon_5g", "z")),
                ("cp_lf",       ("cp_5g_prog", "vctrl"),       ("lf_5g_prog", "vctrl_cp")),
                ("sspd_lf",     ("sspd_5g", "vctrl_ss"),       ("lf_5g_prog", "vctrl_cp")),
                ("sspd_cp_en",  ("sspd_5g", "cp_active"),      ("cp_5g_prog", "cp_en")),
                ("pfd_up_cp",   ("pfd_5g_prog", "up"),         ("cp_5g_prog", "up")),
                ("pfd_upb_cp",  ("pfd_5g_prog", "up_b"),       ("cp_5g_prog", "up_b")),
                ("pfd_dn_cp",   ("pfd_5g_prog", "dn"),         ("cp_5g_prog", "dn")),
                ("pfd_dnb_cp",  ("pfd_5g_prog", "dn_b"),       ("cp_5g_prog", "dn_b")),
                ("pfd_up_mon",  ("pfd_5g_prog", "up"),         ("pll_mon_5g", "up")),
                ("pfd_dn_mon",  ("pfd_5g_prog", "dn"),         ("pll_mon_5g", "dn")),
                ("fb250",       ("div_ab_5g_v2", "fb250"),     ("pfd_5g_prog", "fb")),
                ("ref_pfd",     ("digital_v4", "ref_clk"),     ("pfd_5g_prog", "ref")),
                ("ref_sspd",    ("digital_v4", "ref_clk"),     ("sspd_5g", "ref")),
                ("rstb_pfd",    ("digital_v4", "pfd_rst_b"),   ("pfd_5g_prog", "rst_b")),
                ("rstb_sspd",   ("digital_v4", "pfd_rst_b"),   ("sspd_5g", "rst_b")),
                ("sspd_lk",     ("digital_v4", "pll_locked"),  ("sspd_5g", "lock_det")),
                ("mon_hi",      ("pll_mon_5g", "hi"),          ("digital_v4", "hi_async")),
                ("mon_lo",      ("pll_mon_5g", "lo"),          ("digital_v4", "lo_async")),
                ("mon_late",    ("pll_mon_5g", "late"),        ("digital_v4", "pw_late_async")),
                ("mon_clrb",    ("pll_mon_5g", "clr_b"),       ("digital_v4", "pll_pw_clr_b")),
                ("mon_lo0",     ("pll_mon_5g", "lo0"),         ("digital_v4", "pll_lo_code[0]")),
                ("mon_hi3",     ("pll_mon_5g", "hi3"),         ("digital_v4", "pll_hi_code[3]")),
                ("vco_b0",      ("digital_v4", "vco_code[0]"), ("lc_vco_oct", "b0")),
                ("vco_b3",      ("digital_v4", "vco_code[3]"), ("lc_vco_oct", "b3")),
                ("vbg_ldo",     ("bias_top_v2", "vbg"),        ("ldo_kelvin", "bg")),
                ("vbg_tx",      ("bias_top_v2", "vbg"),        ("tx_sst_v6_r2", "vbg")),
                ("bias_cp",     ("bias_top_v2", "icp"),        ("cp_5g_prog", "ibias")),
                ("bias_sspd",   ("bias_top_v2", "i_ldo1"),     ("sspd_5g", "ibias")),
                ("icml",        ("bias_top_v2", "icml"),       ("clk_host_5g", "ibias")),
                ("ictle",       ("bias_top_v2", "ictle"),      ("rx_top_5g", "ibias_ctle")),
                ("vcm",         ("bias_top_v2", "vcm"),        ("rx_top_5g", "vcm_ref")),
                ("pi_a0",       ("digital_v4", "rx_select_a[0]"), ("rx_top_5g", "a0")),
                ("pi_f7",       ("digital_v4", "rx_fine_b[7]"),   ("rx_top_5g", "f7")),
                # Power domain memberships (ALL 20 macros!)
                ("vddq_vco",    ("ldo_kelvin", "quiet"),       ("lc_vco_oct", "vdd")),
                ("vddq_lf",     ("ldo_kelvin", "quiet"),       ("lf_5g_prog", "vdd")),
                ("vddq_cp",     ("ldo_kelvin", "quiet"),       ("cp_5g_prog", "vdd")),
                ("vddq_sspd",   ("ldo_kelvin", "quiet"),       ("sspd_5g", "vdd")),
                ("vdda_pfd",    ("clk_host_5g", "vdd_clk"),    ("pfd_5g_prog", "vdd")),
                ("vdda_mon",    ("clk_host_5g", "vdd_clk"),    ("pll_mon_5g", "vdd")),
                ("vdda_div",    ("clk_host_5g", "vdd_clk"),    ("div_ab_5g_v2", "vdd")),
                ("vdda_tq",     ("clk_host_5g", "vdd_clk"),    ("tx_qdiv2_5g", "vdd")),
                ("vddtx_cl",    ("tx_sst_v6_r2", "vdd"),       ("esd_clamp_tx", "vdd")),
                ("vddtx_iop",   ("tx_sst_v6_r2", "vdd"),       ("io_tx_p", "vdd")),
                ("vddtx_ion",   ("tx_sst_v6_r2", "vdd"),       ("io_tx_n", "vdd")),
                ("vddrx_cl",    ("rx_top_5g", "vdd"),          ("esd_clamp_rx", "vdd")),
                ("vddrx_ion",   ("rx_top_5g", "vdd"),          ("io_rx_n", "vdd")),
                ("vddrx_iop",   ("rx_top_5g", "vdd"),          ("io_rx_p", "vdd")),
                ("hv33_dir",    ("ldo_kelvin", "vin"),         ("DEC_HV33_DIR_0_0", "vdd")),
                ("hv33_rdin",   ("ldo_kelvin", "vin"),         ("DEC_HV33_RDAMP15", "vdd_in")),
                ("hv33_rddn",   ("DEC_HV33_RDAMP15", "vdd_damp"), ("DEC_HV33_DAMP_0_0", "vdd")),
                ("dec_a_vdd",   ("clk_host_5g", "vdd_clk"),    ("DEC_A_0_0", "vdd")),
                ("dec_as_vdd",  ("clk_host_5g", "vdd_clk"),    ("DEC_A_S_0_0", "vdd")),
                ("dec_d_vdd",   ("digital_v4", "VPWR"),        ("DEC_D_0_0", "vdd")),
                ("dec_de_vdd",  ("digital_v4", "VPWR"),        ("DEC_D_E_0_0", "vdd")),
                ("dec_tx_vdd",  ("tx_sst_v6_r2", "vdd"),       ("DEC_TX_E_0_0", "vdd")),
                ("dec_rx_vdd",  ("rx_top_5g", "vdd"),          ("DEC_RX_S_0_0", "vdd")),
                ("dec_q_vdd",   ("ldo_kelvin", "quiet"),       ("DEC_Q_0_0", "vdd")),
                ("dec_b_vdd",   ("bias_top_v2", "vdd"),        ("DEC_BIAS_0_0", "vdd")),
                ("vss_vco",     ("ldo_kelvin", "vss"),         ("lc_vco_oct", "vss")),
                ("vss_sspd",    ("ldo_kelvin", "vss"),         ("sspd_5g", "vss")),
                ("vss_pfd",     ("ldo_kelvin", "vss"),         ("pfd_5g_prog", "vss")),
                ("vss_mon",     ("ldo_kelvin", "vss"),         ("pll_mon_5g", "vss")),
                ("vss_rx",      ("ldo_kelvin", "vss"),         ("rx_top_5g", "vss")),
                ("vss_tx",      ("ldo_kelvin", "vss"),         ("tx_sst_v6_r2", "vss")),
                ("vss_dig",     ("ldo_kelvin", "vss"),         ("digital_v4", "VGND")),
                ("vss_cl_tx",   ("ldo_kelvin", "vss"),         ("esd_clamp_tx", "vss")),
                ("vss_cl_rx",   ("ldo_kelvin", "vss"),         ("esd_clamp_rx", "vss")),
                ("vss_io_txp",  ("ldo_kelvin", "vss"),         ("io_tx_p", "vss")),
                ("vss_io_txn",  ("ldo_kelvin", "vss"),         ("io_tx_n", "vss")),
                ("vss_io_rxn",  ("ldo_kelvin", "vss"),         ("io_rx_n", "vss")),
                ("vss_io_rxp",  ("ldo_kelvin", "vss"),         ("io_rx_p", "vss")),
            ]
            for tag, (ia, pa), (ib, pb) in conn_checks:
                na, nb = gnet(ia, pa), gnet(ib, pb)
                must_conn_res[tag] = {"ok": bool(na is not None and nb is not None and na == nb), "a": na, "b": nb}

            dom_reps = [
                ("HV33",  ("ldo_kelvin", "vin")),
                ("BIAS",  ("bias_top_v2", "vdd")),
                ("VDDQ",  ("ldo_kelvin", "quiet")),
                ("VDDA",  ("div_ab_5g_v2", "vdd")),
                ("VDDTX", ("tx_sst_v6_r2", "vdd")),
                ("VDDRX", ("rx_top_5g", "vdd")),
                ("VDDD",  ("digital_v4", "VPWR")),
                ("VSS",   ("ldo_kelvin", "vss")),
            ]
            diff_checks = [
                ("pfd_vdd_vs_vddq",  ("pfd_5g_prog", "vdd"),       ("ldo_kelvin", "quiet")),
                ("mon_vdd_vs_vddq",  ("pll_mon_5g", "vdd"),        ("ldo_kelvin", "quiet")),
                ("hv33_damp_series", ("ldo_kelvin", "vin"),        ("DEC_HV33_DAMP_0_0", "vdd")),
                ("hv33_damp_vs_vss", ("DEC_HV33_DAMP_0_0", "vdd"), ("ldo_kelvin", "vss")),
                ("vco_vdd_vs_vss",   ("lc_vco_oct", "vdd"),        ("lc_vco_oct", "vss")),
                ("vco_ip_vs_in",     ("lc_vco_oct", "ip"),         ("lc_vco_oct", "in")),
                ("vco_qp_vs_qn",     ("lc_vco_oct", "qp"),         ("lc_vco_oct", "qn")),
                ("vco_ip_vs_qp",     ("lc_vco_oct", "ip"),         ("lc_vco_oct", "qp")),
                ("vctrl_vs_vctrlcp", ("lf_5g_prog", "vctrl"),      ("lf_5g_prog", "vctrl_cp")),
                ("vctrl_vs_vdd",     ("lc_vco_oct", "vctrl"),      ("lc_vco_oct", "vdd")),
                ("vctrl_vs_vss",     ("lc_vco_oct", "vctrl"),      ("lc_vco_oct", "vss")),
                ("up_vs_upb",        ("cp_5g_prog", "up"),         ("cp_5g_prog", "up_b")),
                ("dn_vs_dnb",        ("cp_5g_prog", "dn"),         ("cp_5g_prog", "dn_b")),
                ("up_vs_dn",         ("cp_5g_prog", "up"),         ("cp_5g_prog", "dn")),
                ("fb250_vs_vss",     ("pfd_5g_prog", "fb"),        ("ldo_kelvin", "vss")),
                ("icml_vs_vss",      ("bias_top_v2", "icml"),      ("ldo_kelvin", "vss")),
                ("rx_in_p_vs_n",     ("io_rx_p", "pad"),           ("io_rx_n", "pad")),
                ("tx_pad_p_vs_n",    ("io_tx_p", "pad"),           ("io_tx_n", "pad")),
                ("tx_p_vs_vss",      ("io_tx_p", "pad"),           ("io_tx_p", "vss")),
                ("tx_n_vs_vss",      ("io_tx_n", "pad"),           ("io_tx_n", "vss")),
                ("rx_p_vs_vss",      ("io_rx_p", "pad"),           ("io_rx_p", "vss")),
                ("rx_n_vs_vss",      ("io_rx_n", "pad"),           ("io_rx_n", "vss")),
                ("tx_p_vs_vddtx",    ("io_tx_p", "pad"),           ("io_tx_p", "vdd")),
                ("rx_p_vs_vddrx",    ("io_rx_p", "pad"),           ("io_rx_p", "vdd")),
                ("clk2p5_vs_vss",    ("clk_host_5g", "ic_p"),      ("ldo_kelvin", "vss")),
                ("ref_clk_vs_vss",   ("pfd_5g_prog", "ref"),       ("ldo_kelvin", "vss")),
                ("rst_b_vs_vss",     ("pfd_5g_prog", "rst_b"),     ("ldo_kelvin", "vss")),
                ("rx_wd0_vs_wclk",   ("rx_top_5g", "wd0"),         ("rx_top_5g", "wclk")),
                ("tx_d0_vs_vss",     ("tx_sst_v6_r2", "din0"),     ("tx_sst_v6_r2", "vss")),
                ("tx_phi0_vs_phi90", ("tx_sst_v6_r2", "phi0"),     ("tx_sst_v6_r2", "phi90")),
                ("pi_a0_vs_f7",      ("rx_top_5g", "a0"),          ("rx_top_5g", "f7")),
            ]
            for i_a in range(len(dom_reps)):
                for i_b in range(i_a + 1, len(dom_reps)):
                    diff_checks.append((f"dom_{dom_reps[i_a][0]}_vs_{dom_reps[i_b][0]}", dom_reps[i_a][1], dom_reps[i_b][1]))
            for tag, (ia, pa), (ib, pb) in diff_checks:
                na, nb = gnet(ia, pa), gnet(ib, pb)
                must_diff_res[tag] = {"ok": bool(na is not None and nb is not None and na != nb), "a": na, "b": nb}
            hier_ok = (
                vco_internal_audit["vco_guard_ring_unshorted_ok"]
                and all(v["ok"] for v in must_conn_res.values())
                and all(v["ok"] for v in must_diff_res.values())
            )
        gds_path = work / f"{top_name}.gds"
        gds_bytes = gds_path.stat().st_size if ("TOP_GDS_OK" in res.log and gds_path.exists()) else 0
        magic_verify = {
            "elapsed_s": round(time.time() - tm0, 1),
            "drc_total": drc_total,
            "drc_rules": drc_rules[:20],
            "gds_bytes": gds_bytes,
            "ext2spice_ok": ext_ok,
            "hier_audit_ok": hier_ok,
            "vco_internal_audit": vco_internal_audit,
            "must_connect_pass": sum(1 for v in must_conn_res.values() if v["ok"]),
            "must_connect_total": len(must_conn_res),
            "must_differ_pass": sum(1 for v in must_diff_res.values() if v["ok"]),
            "must_differ_total": len(must_diff_res),
            "must_connect_fails": {k: v for k, v in must_conn_res.items() if not v["ok"]},
            "must_differ_fails": {k: v for k, v in must_diff_res.items() if not v["ok"]},
        }
        print(
            f"[magic_top_5g_v3] elapsed={magic_verify['elapsed_s']}s | DRC_TOTAL={drc_total} ({len(drc_rules)} rules) | "
            f"GDS={gds_bytes/1048576:.2f}MB | ext2spice={ext_ok} | hier_audit_ok={hier_ok} "
            f"(vco_int={vco_internal_audit.get('vco_guard_ring_unshorted_ok')}, "
            f"conn={magic_verify['must_connect_pass']}/{magic_verify['must_connect_total']}, "
            f"diff={magic_verify['must_differ_pass']}/{magic_verify['must_differ_total']})",
            flush=True,
        )
        for r in drc_rules[:10]:
            print(f"    DRC {r['count']:4d} | {r['rule']}", flush=True)
        if magic_verify["must_connect_fails"]:
            print(f"    CONN_FAILS: {list(magic_verify['must_connect_fails'].items())[:8]}", flush=True)
        if magic_verify["must_differ_fails"]:
            print(f"    DIFF_FAILS: {list(magic_verify['must_differ_fails'].items())[:8]}", flush=True)

    summary = {
        "cell": top_name,
        "digital_variant": digital_variant,
        "layout_plan": "v3_fullswing_io",
        "mag": str(top_mag.relative_to(REPO)),
        "png": str(out_png.relative_to(REPO)),
        "core_w_um": core_w,
        "core_h_um": core_h,
        "core_area_mm2": round(core_area / 1e6, 4),
        "aspect_ratio": round(core_w / core_h, 2),
        "macro_count": len(macros),
        "core_macro_count": len(core_macros),
        "active_core_area_mm2": round(active_core_area / 1e6, 4),
        "active_core_density_pct": round(100.0 * active_core_area / core_area, 1),
        "io_esd_area_mm2": round(io_esd_area / 1e6, 4),
        "decap_version": "v2_20261127",
        "decap_bank_area_um2": round(decap_area, 1),
        "decap_area_pct": round(100.0 * decap_area / core_area, 1),
        "decap_tiles_total": tot_tiles,
        "decap_tiles_breakdown": {
            "direct_1v8": tot_tiles_dir,
            "damped_1v8": tot_tiles_dmp,
            "hv33_direct": tot_tiles_hv,
            "hv33_damped_16p5ohm": tot_tiles_hvd,
        },
        "decap_top_cap_pf": tot_top_cap_pf,
        "tx_v6_r2_builtin_mim_pf": 28.0,
        "decap_by_domain": dict(tile_counts),
        "decap_unit_drc_clean": decap_sum["all_drc_clean"],
        "em_hardening": {
            "west_m5_vss_slit_y_um": [y_slit_lo, y_slit_hi],
            "west_m5_vss_slit_width_um": round(y_slit_hi - y_slit_lo, 1),
            "vco_vss_east_bridge_y_um": [y_vss_vco_lo, y_vss_vco_hi],
            "coil_north_keepout_um": coil_n_keep,
            "coil_south_keepout_um": coil_s_keep,
            "closed_m5_loops_around_inductor": 0,
            "guard_moat_decap_vss_ties": 0,
        },
        "routed_metrics": routed_metrics,
        "top_audit_v3": top_audit,
        "magic_verify": magic_verify,
        "elapsed_s": round(time.time() - t0, 2),
    }
    (work / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(
        f"[chip_top_5g_v3] DONE ({summary['elapsed_s']}s): Core {core_w:.0f}x{core_h:.0f} um = {summary['core_area_mm2']} mm^2 | "
        f"20 Macros (Core density={summary['active_core_density_pct']}%) | Decap v2={tot_tiles} tiles ({tot_top_cap_pf}+28 pF) | "
        f"Coil N/S={coil_n_keep}/{coil_s_keep} um | RX_crossings={rx_crossings}",
        flush=True,
    )
    return summary


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--digital-variant", choices=["v4p1"], default="v4p1")
    ap.add_argument("--drc", action="store_true", help="Run real Magic full-rule top-level DRC check")
    ap.add_argument("--gds", action="store_true", help="Export merged full-chip GDSII")
    ap.add_argument("--extract", action="store_true", help="Run real Magic hierarchical ext2spice connectivity/short audit")
    ap.add_argument("--out", "--work-dir", dest="out", type=Path, default=None)
    args = ap.parse_args()
    out = args.out or (REPO / "results/layout/chip_top_5g_20261129/plan_v3_fullswing_io")
    build_chip_top_5g_v3(
        out,
        digital_variant=args.digital_variant,
        run_drc=args.drc,
        run_extract=args.extract,
        export_gds=args.gds,
    )


if __name__ == "__main__":
    main()
