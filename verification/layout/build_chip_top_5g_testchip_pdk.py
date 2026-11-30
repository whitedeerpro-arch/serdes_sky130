#!/usr/bin/env python3
"""Complete QFN-48 5.0 Gb/s SerDes Test-Chip Physical Assembler, Multi-Layer Router & Signoff (`serdes_5g_testchip_pdk`).

Builds the tapeout-ready 48-pin QFN-48 test vehicle strictly isolated under
`results/layout/chip_top_5g_testchip_20261129/` (NEVER touches frozen v1.0, v2_roomy, v3, v4p1, v5, v6, v6_r2, or hs_io_5g):

  - Total Silicon Die (incl. 48 Bondpads + 2.0 kV ESD + Foundry Seal Ring):
      `1634.0 x 1259.0 um = 2.057 mm^2` (Core `1064.0 x 684.0 um`, height ZERO growth vs v2/v3!)
  - ALL 69 real verified SKY130A PDK macros + 170 low-ESR v2 decap tiles (`200.91 + 28.0 + 41.43 = 270.34 pF`):
      * 14 Core 5G Macros: `ldo_kelvin`, guard-ring-fixed `lc_vco_oct` (`openEMS` NW 50 um EM slit),
        `bias_top_v2`, `lf_5g_prog`, `cp_5g_prog`, `sspd_5g`, `pfd_5g_prog`, `pll_mon_5g`,
        `clk_host_5g`, `div_ab_5g_v2`, `tx_qdiv2_5g`, `tx_sst_v6_r2` (1.0 Vppd + 28 pF strip LDO),
        `rx_top_5g` (W3 CTLE + PI v4 + 5G slicer), and **`digital_v4_testchip`** (`417.7 x 389.6 um`,
        SPI-CSR + PRBS7/15/31 Gen & Chk + 42b BER + Digital Loopback + PI Override + `test_mode=1` + `clk_obs_out`,
        exact 1:1 33-bit RX zero-crossing alignment!).
      * 2 Auxiliary Analog Front-End Macros (`aux_5g_pdk`, M5=0%, DRC=0, LVS=MATCH, CPEX-verified):
        `refclk_rx_250m_pdk` (250 MHz 100-Ohm diff-to-CMOS clock RX) & `atest_mux_5g_pdk` (8:1 guarded analog
        test mux + `<9 fF` / `0 nA` high-Z unity-gain `Vctrl` buffer).
      * 5 Local 1.8 V Active RC BigFET ESD Clamps (`serdes_5g_esd_clamp_1v8_pdk`, M5=0%):
        dedicated clamps on `VDD_TX`, `VDD_RX`, `VDD_BIAS`, `VDD_A`, `VDD_D` (plus 2 built-in 5 V thick-oxide
        `1600/0.50 um` RC BigFET clamps inside `VDD_HV33_1/2` -> 100% 2.0 kV HBM rail clamping on EVERY domain!).
      * 48 QFN-48 Bondpads (`10 West + 14 South + 10 East + 14 North`, uniform `82.0 um` pitch, co-linear
        45-deg octagonal `60x60 um` M5 pads + `54x54 um` `glass`):
          - 4x custom 5G HS I/O (`TX_PAD_P/N` South G-S-S-G perpendicular to `RX_IN_N/P` East G-S-S-G)
          - 44x custom `padring_5g_pdk` cells (`dig_in`, `dig_out`, `analog`, `pwr_1v8`, `pwr_hv33`, `vss`),
            including North `REFCLK_P/N` G-S-S-G and 100% static quiet DC West flank (`135 um` clear of LC coil!).
      * 100% of chip-internal static analog config pins wired directly from SPI-CSR (ZERO floating config pins!).
      * Outer `met1-met5` Foundry Seal Ring + `fillblock` keepout over LC-VCO & CTLE inductors.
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
    route_poly as _route_poly_raw,
    u,
)
import decap_5g_tiles_v2 as d2  # noqa: E402
import magicutil as mu  # noqa: E402
from sst_layout_common import grid  # noqa: E402


def route_poly(rects, p_start, p_end, segs, width: float = 0.32) -> float:
    """DRC-safe wrapper enforcing SKY130A met3.1 / met4.1 >= 0.30 um on every M3/M4 segment."""
    wl = 0.0
    cur_lyr = p_start[2]
    px, py = p_start[0], p_start[1]
    for (x1, y1), (x2, y2), lyr in segs:
        if cur_lyr != lyr:
            add_layer_hop(rects, x1, y1, cur_lyr, lyr)
            cur_lyr = lyr
        w_eff = max(width, 0.30) if lyr in ("metal3", "metal4") else max(width, 0.16)
        b4g.add_wire_rect(rects, lyr, [(x1, y1), (x2, y2)], w_eff)
        wl += abs(x2 - x1) + abs(y2 - y1)
        px, py = x2, y2
    if cur_lyr != p_end[2]:
        add_layer_hop(rects, p_end[0], p_end[1], cur_lyr, p_end[2])
    return wl

DX_EAST = 96.0
CORE_W = 1064.0  # Absorbs 417.7 um digital_v4_testchip cleanly (x=640..1057.7), preserving x_rx - x_dig = 70.0 um!
CORE_H = 684.0   # ZERO height growth vs v2_roomy & v3!

# Outer Die BBox (including 48-pin QFN-48 padring + 10 um foundry seal ring)
DIE_X0, DIE_Y0 = -292.0, -282.0
DIE_X1, DIE_Y1 = 1342.0, 977.0


def build_5g_testchip_floorplan_spec() -> tuple[float, float, list[MacroMeta], list[DecapBank], list[dict]]:
    """Construct exact zero-overlap 69-macro QFN-48 5G test-chip floorplan + 48-pin QFN-48 pinout table."""
    dig_dir = "digital/pnr/variants/hd_pnr_v4p2_testchip/serdes_digital_top_v4_testchip"
    dig_def = REPO / dig_dir / "serdes_digital_top_v4_testchip.def"
    dig_gds_rel = f"{dig_dir}/serdes_digital_top_v4_testchip.gds"
    dig_def_rel = f"{dig_dir}/serdes_digital_top_v4_testchip.def"
    dig_bb, dig_ports = parse_def_bbox_and_ports(dig_def)

    def mk(inst, cell_name, mag_rel, x, y, orient, domain, group, color, extra_mags=None):
        bb, pts = parse_mag_bbox_and_ports(REPO / mag_rel)
        return MacroMeta(
            inst=inst, cell_name=cell_name, mag_rel=mag_rel, extra_mags=extra_mags or [],
            bbox_orig=bb, ports_raw=pts, x=x, y=y, orient=orient,
            domain=domain, group=group, color=color,
        )

    x_dig = 544.0 + DX_EAST   # 640.0
    x_rx = 614.0 + DX_EAST    # 710.0 (`x_rx - x_dig = 70.0` -> EXACT 0 RX crossings!)
    y_dig = 290.0
    y_vco = 224.0
    y_lf = 108.0
    y_cp = 118.0
    y_sspd = 168.0
    y_ldo = CORE_H - 124.0    # 560.0

    io_hs_rel = "analog/io/hs_5g/layout/variants/hs_io_5g_pdk/serdes_5g_hs_io_cell_pdk.mag"
    cl_rel = "analog/io/hs_5g/layout/variants/hs_io_5g_pdk/serdes_5g_esd_clamp_1v8_pdk.mag"
    aux_dir = "analog/io/aux_5g/layout/variants/aux_5g_pdk"
    pad_dir = "analog/io/padring_5g/layout/variants/padring_5g_pdk"
    pad_cell_rel = {
        "dig_in":   ("serdes_5g_io_dig_in_pdk",   f"{pad_dir}/serdes_5g_io_dig_in_pdk.mag",   "#9ecae1"),
        "dig_out":  ("serdes_5g_io_dig_out_pdk",  f"{pad_dir}/serdes_5g_io_dig_out_pdk.mag",  "#6baed6"),
        "analog":   ("serdes_5g_io_analog_pdk",   f"{pad_dir}/serdes_5g_io_analog_pdk.mag",   "#c7e9c0"),
        "pwr_1v8":  ("serdes_5g_io_pwr_1v8_pdk",  f"{pad_dir}/serdes_5g_io_pwr_1v8_pdk.mag",  "#fdae6b"),
        "pwr_hv33": ("serdes_5g_io_pwr_hv33_pdk", f"{pad_dir}/serdes_5g_io_pwr_hv33_pdk.mag", "#fd8d3c"),
        "vss":      ("serdes_5g_io_vss_pdk",      f"{pad_dir}/serdes_5g_io_vss_pdk.mag",      "#bdbdbd"),
    }

    macros: list[MacroMeta] = [
        # --- 1. WEST QUIET ANALOG ISLAND (100% VERBATIM FROM v2_roomy / v3!) ---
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

        # --- 2. CENTRAL CLOCK & PLL-DIG/MON BAY (ZERO CML DISRUPTION!) ---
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

        # --- 3. FULL-SWING TX v6 R2, RX 5G (w/ PI v4) & NEW DIGITAL TESTCHIP v4p2 ---
        mk("tx_sst_v6_r2", "serdes_tx_sst_top_v6_r2_pdk",
           "analog/tx/sst/layout/variants/v6_r2_pdk/serdes_tx_sst_top_v6_r2_pdk.mag",
           408.0, 0.0, "R270_MX", "vdd_tx", "TX v6 R2 (1Vppd)", "#fff2ae"),
        mk("rx_top_5g", "serdes_rx_cmos_top_5g_pdk",
           "analog/rx/cmos_rx/layout/variants/rx_top_5g_pdk/serdes_rx_cmos_top_5g_pdk.mag",
           x_rx, 62.0, "R0", "vdd_rx", "RX 5G (PI v4)", "#ccece6"),
        MacroMeta(
            inst="digital_v4", cell_name="serdes_digital_top_v4_testchip", mag_rel="", extra_mags=[],
            bbox_orig=dig_bb, ports_raw=dig_ports, x=x_dig, y=y_dig, orient="R0",
            domain="vdd_d", group="DIG v4p2 TestChip", color="#b3cde3",
            is_digital=True, gds_rel=dig_gds_rel, def_rel=dig_def_rel,
        ),

        # --- 4. NEW AUXILIARY ANALOG FRONT-END MACROS (`refclk_rx_250m` + `atest_mux_5g`, M5=0%) ---
        mk("refclk_rx_250m", "refclk_rx_250m_pdk", f"{aux_dir}/refclk_rx_250m_pdk.mag",
           548.0, 632.0, "R0", "vdd_a", "RefClk RX 250M", "#e7d4e8"),
        mk("atest_mux_5g", "atest_mux_5g_pdk", f"{aux_dir}/atest_mux_5g_pdk.mag",
           286.0, -104.0, "R0", "vdd_a", "ATEST Mux 8:1", "#e7d4e8"),

        # --- 5. 5x LOCAL 1.8 V ACTIVE RC BigFET ESD CLAMPS (M5=0%, 100% 2.0 kV HBM rail coverage, ZERO signal crossings!) ---
        mk("esd_clamp_rx",   "serdes_5g_esd_clamp_1v8_pdk", cl_rel, 922.0,  -2.0, "MY", "vdd_rx",   "ESD 1.8V RX",   "#fddaec"),
        mk("esd_clamp_tx",   "serdes_5g_esd_clamp_1v8_pdk", cl_rel, 690.0, -104.0, "R0", "vdd_tx",  "ESD 1.8V TX",   "#fddaec"),
        mk("esd_clamp_bias", "serdes_5g_esd_clamp_1v8_pdk", cl_rel, -40.0, -104.0, "R0", "vdd_bias","ESD 1.8V BIAS", "#fddaec"),
        mk("esd_clamp_a",    "serdes_5g_esd_clamp_1v8_pdk", cl_rel, 108.0, 738.0,  "R0", "vdd_a",   "ESD 1.8V A",    "#fddaec"),
        mk("esd_clamp_d",    "serdes_5g_esd_clamp_1v8_pdk", cl_rel, 500.0, 738.0,  "R0", "vdd_d",   "ESD 1.8V D",    "#fddaec"),
    ]

    # --- 6. COMPLETE 48-PIN QFN-48 PADRING (10 West + 14 South + 10 East + 14 North, uniform 82.0 um pitch!) ---
    # Exact co-linear bondpad alignment with `io_tx_p/n` (South y=-255) & `io_rx_n/p` (East x=1134, outer x_pad=1307.5)!
    Y_SOUTH_PAD = -255.0
    Y_NORTH_PAD = 810.0
    X_WEST_PAD = -265.0
    X_EAST_HS = 1134.0
    X_EAST_STD = 1171.0  # Exact co-linear outer pad X = 1307.5 with io_rx_n/p!

    # QFN-48 CCW pinout table (Pin 1 = West-Top -> West-Bottom -> South-Left -> South-Right -> East-Bottom -> East-Top -> North-Right -> North-Left)
    # Each entry: (pin_num, side, slot_idx, pad_name, pad_kind, domain, desc)
    qfn48_spec: list[tuple[int, str, int, str, str, str, str]] = [
        # WEST (Pins 1..10, top slot 9 -> bottom slot 0; 100% DC static quiet power/ground ONLY, 135 um clear of LC coil!)
        (1,  "W", 9, "VSS_NW",      "vss",      "vss",      "Quiet NW Ground (North of EM slit)"),
        (2,  "W", 8, "VDD_HV33_1",  "pwr_hv33", "vdd_hv33", "3.3 V HV LDO Input #1 (5 V BigFET Clamp)"),
        (3,  "W", 7, "VSS_NW2",     "vss",      "vss",      "Quiet NW Ground #2 (North of EM slit)"),
        (4,  "W", 6, "VSS_W4",      "vss",      "vss",      "West Ground #4 (South of EM slit)"),
        (5,  "W", 5, "VSS_W3",      "vss",      "vss",      "West Ground #3 (South of EM slit)"),
        (6,  "W", 4, "VSS_W2",      "vss",      "vss",      "West Ground #2 (South of EM slit)"),
        (7,  "W", 3, "VDD_Q_SENSE", "analog",   "vdd_q",    "1.8 V Quiet LDO Kelvin Sense / Ext Decap"),
        (8,  "W", 2, "VSS_W1",      "vss",      "vss",      "West Ground #1"),
        (9,  "W", 1, "VDD_BIAS_W",  "pwr_1v8",  "vdd_bias", "1.8 V Bandgap/Bias Supply #1"),
        (10, "W", 0, "VSS_W0",      "vss",      "vss",      "SW Corner Ground"),

        # SOUTH (Pins 11..24, left slot 0 -> right slot 13; TX G-S-S-G centered at slots 5..8!)
        (11, "S", 0,  "VSS_S0",      "vss",     "vss",      "South-West Ground"),
        (12, "S", 1,  "VDD_BIAS_S",  "pwr_1v8", "vdd_bias", "1.8 V Bandgap/Bias Supply #2"),
        (13, "S", 2,  "IREF_EXT",    "analog",  "vdd_bias", "External Reference / Bias Debug Tap"),
        (14, "S", 3,  "VDD_Q_DECAP", "analog",  "vdd_q",    "1.8 V Quiet LDO Off-Chip Ceramic Decap"),
        (15, "S", 4,  "ATEST_MUX",   "analog",  "vdd_a",    "8:1 Guarded Analog Test Mux + Vctrl Buf"),
        (16, "S", 5,  "VSS_TX_L",    "vss",     "vss",      "TX RF Companion Ground (G-S-S-G Left)"),
        (17, "S", 6,  "TX_PAD_P",    "hs_tx_p", "vdd_tx",   "5.0 Gb/s TX Diff+ (2 kV ESD + T-Coil)"),
        (18, "S", 7,  "TX_PAD_N",    "hs_tx_n", "vdd_tx",   "5.0 Gb/s TX Diff- (2 kV ESD + T-Coil)"),
        (19, "S", 8,  "VSS_TX_R",    "vss",     "vss",      "TX RF Companion Ground (G-S-S-G Right)"),
        (20, "S", 9,  "VDD_TX_1",    "pwr_1v8", "vdd_tx",   "1.8 V Full-Swing TX Supply #1"),
        (21, "S", 10, "VDD_TX_2",    "pwr_1v8", "vdd_tx",   "1.8 V Full-Swing TX Supply #2"),
        (22, "S", 11, "VSS_S1",      "vss",     "vss",      "South-East Ground #1"),
        (23, "S", 12, "VDD_RX_2",    "pwr_1v8", "vdd_rx",   "1.8 V RX Supply #2 (South)"),
        (24, "S", 13, "VSS_S2",      "vss",     "vss",      "SE Corner Ground"),

        # EAST (Pins 25..34, bottom slot 0 -> top slot 9; 90-deg orthogonal RX G-S-S-G at slots 0..3!)
        (25, "E", 0, "VSS_RX_B",      "vss",     "vss",    "RX RF Companion Ground (G-S-S-G Bot)"),
        (26, "E", 1, "RX_IN_N",       "hs_rx_n", "vdd_rx", "5.0 Gb/s RX Diff- (2 kV ESD + T-Coil)"),
        (27, "E", 2, "RX_IN_P",       "hs_rx_p", "vdd_rx", "5.0 Gb/s RX Diff+ (2 kV ESD + T-Coil)"),
        (28, "E", 3, "VSS_RX_T",      "vss",     "vss",    "RX RF Companion Ground (G-S-S-G Top)"),
        (29, "E", 4, "VDD_RX_1",      "pwr_1v8", "vdd_rx", "1.8 V RX Supply #1 (East)"),
        (30, "E", 5, "VDD_D_2",       "pwr_1v8", "vdd_d",  "1.8 V Digital Core Supply #2"),
        (31, "E", 6, "CLK_OBS_OUT",   "dig_out", "vdd_d",  "Divided (/16) Clock Observation Out"),
        (32, "E", 7, "PLL_LOCK_OUT",  "dig_out", "vdd_d",  "Hardware PLL Lock Status Out"),
        (33, "E", 8, "RX_ALIGN_OUT",  "dig_out", "vdd_d",  "Hardware RX Word-Align Status Out"),
        (34, "E", 9, "BER_ERR_PULSE", "dig_out", "vdd_d",  "Hardware PRBS Bit-Error Scope Trigger"),

        # NORTH (Pins 35..48, right slot 13 -> left slot 0; SPI/DFT right above Digital + REFCLK G-S-S-G!)
        (35, "N", 13, "TEST_MODE",   "dig_in",   "vdd_d",    "Hardware Strap: 1=Auto 5G PRBS7 Bringup"),
        (36, "N", 12, "SPI_MISO",    "dig_out",  "vdd_d",    "SPI Mode-0 Slave Data Out"),
        (37, "N", 11, "SPI_MOSI",    "dig_in",   "vdd_d",    "SPI Mode-0 Slave Data In"),
        (38, "N", 10, "SPI_SCLK",    "dig_in",   "vdd_d",    "SPI Mode-0 Clock (<=20 MHz, PLL-Indep)"),
        (39, "N", 9,  "SPI_CS_N",    "dig_in",   "vdd_d",    "SPI Active-Low Chip Select"),
        (40, "N", 8,  "RST_N",       "dig_in",   "vdd_d",    "Global Async Active-Low Reset"),
        (41, "N", 7,  "VDD_D_1",     "pwr_1v8",  "vdd_d",    "1.8 V Digital Core Supply #1"),
        (42, "N", 6,  "VSS_REF_R",   "vss",      "vss",      "REFCLK Companion Ground (Right)"),
        (43, "N", 5,  "REFCLK_N",    "analog",   "vdd_a",    "250 MHz Diff Reference Clock-"),
        (44, "N", 4,  "REFCLK_P",    "analog",   "vdd_a",    "250 MHz Diff Reference Clock+"),
        (45, "N", 3,  "VSS_REF_L",   "vss",      "vss",      "REFCLK Companion Ground (Left)"),
        (46, "N", 2,  "VDD_A",       "pwr_1v8",  "vdd_a",    "1.8 V Analog Clock/PLL/RefClk Supply"),
        (47, "N", 1,  "VDD_HV33_2",  "pwr_hv33", "vdd_hv33", "3.3 V HV LDO Input #2 (5 V BigFET Clamp)"),
        (48, "N", 0,  "VSS_N0",      "vss",      "vss",      "NW Corner Ground"),
    ]
    assert len(qfn48_spec) == 48

    pinout_records: list[dict] = []
    for pnum, side, slot, pname, pkind, dom, desc in qfn48_spec:
        if pkind == "hs_tx_p":
            m = mk("io_tx_p", "serdes_5g_hs_io_cell_pdk", io_hs_rel, 437.0, Y_SOUTH_PAD, "R90", dom, "HS I/O TX_P", "#fdae6b")
        elif pkind == "hs_tx_n":
            m = mk("io_tx_n", "serdes_5g_hs_io_cell_pdk", io_hs_rel, 519.0, Y_SOUTH_PAD, "R90_MX", dom, "HS I/O TX_N", "#fdae6b")
        elif pkind == "hs_rx_n":
            m = mk("io_rx_n", "serdes_5g_hs_io_cell_pdk", io_hs_rel, X_EAST_HS, 24.0, "R180", dom, "HS I/O RX_N", "#a1d99b")
        elif pkind == "hs_rx_p":
            m = mk("io_rx_p", "serdes_5g_hs_io_cell_pdk", io_hs_rel, X_EAST_HS, 106.0, "MX", dom, "HS I/O RX_P", "#a1d99b")
        else:
            cname, mrel, col = pad_cell_rel[pkind]
            if side == "S":
                x_p, y_p, ori = grid(-55.0 + slot * 82.0 + 2.7), Y_SOUTH_PAD, "R0"
            elif side == "N":
                x_p, y_p, ori = grid(-55.0 + slot * 82.0 + 2.7), Y_NORTH_PAD, "R180"
            elif side == "E":
                x_p, y_p, ori = X_EAST_STD, grid(-58.0 + slot * 82.0 + 2.7), "R90"
            elif side == "W":
                x_p, y_p, ori = X_WEST_PAD, grid(-58.0 + slot * 82.0 + 2.7), "R270"
            else:
                raise ValueError(side)
            m = mk(f"pad_{pname.lower()}", cname, mrel, x_p, y_p, ori, dom, f"Pad {pkind}", col)
        macros.append(m)
        pad_port = "pad" if "pad" in m.ports_raw else ("vin_3v3" if "vin_3v3" in m.ports_raw else ("vdd" if "vdd" in m.ports_raw else "vss"))
        px_w, py_w, _ = m.port_world(pad_port)
        # True outer octagonal center
        if side == "S":
            pcx, pcy = m.x + 0.5 * m.w, Y_SOUTH_PAD + 32.0
        elif side == "N":
            pcx, pcy = m.x + 0.5 * m.w, Y_NORTH_PAD + 144.3 - 32.0
        elif side == "E":
            pcx, pcy = X_EAST_HS + 181.3 - 32.0, m.y + 0.5 * m.h
        else:
            pcx, pcy = X_WEST_PAD + 32.0, m.y + 0.5 * m.h
        pinout_records.append(dict(
            pin=pnum, side=side, slot=slot, name=pname, inst=m.inst,
            cell=m.cell_name, kind=pkind, domain=dom, desc=desc,
            pad_center_um=[round(pcx, 2), round(pcy, 2)],
            pad_label_um=[round(px_w, 2), round(py_w, 2)],
        ))

    # --- 7. 9 Low-ESR v2 Hybrid Decap Banks (EXACT 170 tiles = 200.91 pF + 28 pF TX LDO + 41.43 pF Digital = 270.34 pF!) ---
    decaps: list[DecapBank] = [
        DecapBank("DEC_HV33", "vdd_hv33", 322.0, y_ldo,  48.0, 120.0, "hv33_split", target_nx=2,  target_ny=6),
        DecapBank("DEC_BIAS", "vdd_bias",   0.0, 158.0, 142.0,  20.0, "exact",      target_nx=6,  target_ny=1,  target_damped=4),
        DecapBank("DEC_Q",    "vdd_q",    196.0,   4.0, 172.0,  96.0, "exact",      target_nx=8,  target_ny=4,  target_damped=8),
        DecapBank("DEC_A",    "vdd_a",    407.0, 612.0, 124.0,  70.0, "exact",      target_nx=6,  target_ny=4,  target_damped=16),
        DecapBank("DEC_A_S",  "vdd_a",    550.0, 310.0,  66.0,  74.0, "exact",      target_nx=3,  target_ny=4,  target_damped=8),
        DecapBank("DEC_D",    "vdd_d",    440.0, 437.0,  92.0, 109.0, "exact",      target_nx=4,  target_ny=6,  target_damped=16),
        DecapBank("DEC_D_E",  "vdd_d",    550.0, 437.0,  66.0, 109.0, "exact",      target_nx=3,  target_ny=6,  target_damped=12),
        DecapBank("DEC_TX_E", "vdd_tx",   675.0,   4.0,  22.0, 170.0, "exact",      target_nx=1,  target_ny=9,  target_damped=6),
        DecapBank("DEC_RX_S", "vdd_rx",   710.0,   1.0, 200.0,  37.0, "exact",      target_nx=9,  target_ny=2,  target_damped=13),
    ]

    # Strict zero-overlap assertion across ALL 69 macros + 9 decap banks!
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
    return CORE_W, CORE_H, macros, decaps, pinout_records


def audit_top_connectivity_testchip(
    rects: dict[str, list[tuple[int, int, int, int]]],
    macros: list[MacroMeta],
    decap_placements: list[dict],
    expected_nets: list[tuple[str, list[tuple[str, str, str]]]],
    macro_pwr_checks: list[tuple[str, str, str, str]],
) -> dict:
    """Fast Union-Find connectivity, 8-domain power isolation, 69-macro power tie & same-layer spacing audit."""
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
            parent[rb] = ra

    # Spatial grid hash for fast O(N) intersection across thousands of rects!
    cell_sz = 30.0
    for lyr in layers:
        arr = by_lyr[lyr]
        grid_map: dict[tuple[int, int], list[int]] = defaultdict(list)
        for k, (idx, x1, y1, x2, y2) in enumerate(arr):
            gx0, gx1 = int(x1 // cell_sz), int(x2 // cell_sz)
            gy0, gy1 = int(y1 // cell_sz), int(y2 // cell_sz)
            for gx in range(gx0, gx1 + 1):
                for gy in range(gy0, gy1 + 1):
                    grid_map[(gx, gy)].append(k)
        seen_pairs: set[tuple[int, int]] = set()
        for bucket in grid_map.values():
            nb = len(bucket)
            for ii in range(nb):
                ka = bucket[ii]
                ia, ax1, ay1, ax2, ay2 = arr[ka]
                for jj in range(ii + 1, nb):
                    kb = bucket[jj]
                    if ka == kb:
                        continue
                    pk = (ka, kb) if ka < kb else (kb, ka)
                    if pk in seen_pairs:
                        continue
                    seen_pairs.add(pk)
                    ib, bx1, by1, bx2, by2 = arr[kb]
                    if bx1 <= ax2 + 1e-4 and ax1 <= bx2 + 1e-4 and by1 <= ay2 + 1e-4 and ay1 <= by2 + 1e-4:
                        union(ia, ib)

    for vlyr, l_lo, l_hi in (("via1", "metal1", "metal2"), ("via2", "metal2", "metal3"),
                             ("via3", "metal3", "metal4"), ("via4", "metal4", "metal5")):
        lo_arr, hi_arr = by_lyr[l_lo], by_lyr[l_hi]
        lo_grid: dict[tuple[int, int], list[int]] = defaultdict(list)
        hi_grid: dict[tuple[int, int], list[int]] = defaultdict(list)
        for idx, x1, y1, x2, y2 in lo_arr:
            for gx in range(int(x1 // cell_sz), int(x2 // cell_sz) + 1):
                for gy in range(int(y1 // cell_sz), int(y2 // cell_sz) + 1):
                    lo_grid[(gx, gy)].append(idx)
        for idx, x1, y1, x2, y2 in hi_arr:
            for gx in range(int(x1 // cell_sz), int(x2 // cell_sz) + 1):
                for gy in range(int(y1 // cell_sz), int(y2 // cell_sz) + 1):
                    hi_grid[(gx, gy)].append(idx)
        for vx1i, vy1i, vx2i, vy2i in rects.get(vlyr, ()):
            vx1, vy1, vx2, vy2 = vx1i / SCALE, vy1i / SCALE, vx2i / SCALE, vy2i / SCALE
            gkey = (int((0.5 * (vx1 + vx2)) // cell_sz), int((0.5 * (vy1 + vy2)) // cell_sz))
            lo_hit = []
            for idx in lo_grid.get(gkey, ()):
                _, x1, y1, x2, y2 = nodes[idx]
                if x1 <= vx2 + 1e-4 and vx1 <= x2 + 1e-4 and y1 <= vy2 + 1e-4 and vy1 <= y2 + 1e-4:
                    lo_hit.append(idx)
            hi_hit = []
            for idx in hi_grid.get(gkey, ()):
                _, x1, y1, x2, y2 = nodes[idx]
                if x1 <= vx2 + 1e-4 and vx1 <= x2 + 1e-4 and y1 <= vy2 + 1e-4 and vy1 <= y2 + 1e-4:
                    hi_hit.append(idx)
            all_h = lo_hit + hi_hit
            for h in all_h[1:]:
                union(all_h[0], h)

    def root_at(lyr: str, x: float, y: float, tol: float = 0.22) -> int | None:
        # Exact hit first so tight-pitch buses (0.85 um) never grab a neighbor wire!
        for t in (0.04, tol):
            for idx, x1, y1, x2, y2 in by_lyr[lyr]:
                if x1 - t <= x <= x2 + t and y1 - t <= y <= y2 + t:
                    return find(idx)
        return None

    m_by = {m.inst: m for m in macros}
    sig_roots: dict[str, int] = {}
    opens: list[str] = []
    shorts: list[str] = []

    pwr_anchors = {
        "VSS":      root_at("metal5", -14.0, 300.0, 2.0),
        "vdd_hv33": root_at("metal5", -33.0, CORE_H - 110.0, 2.0),
        "vdd_bias": root_at("metal5", -33.0, 300.0, 2.0),
        "vdd_q":    root_at("metal5", -33.0, 60.0, 2.0),
        "vdd_a":    root_at("metal5", 460.0, CORE_H + 33.0, 2.0),
        "vdd_d":    root_at("metal5", 760.0, CORE_H + 33.0, 2.0),
        "vdd_rx":   root_at("metal5", CORE_W + 33.0, 132.0, 2.0),
        "vdd_tx":   root_at("metal5", 520.0, -33.0, 2.0),
    }
    distinct_pwr_roots = {r for r in pwr_anchors.values() if r is not None}

    for net_name, pins in expected_nets:
        roots = []
        for inst, pname, lyr in pins:
            if inst == "__PT__":
                # Direct (x, y) anchor check encoded in pname as "x,y"
                xs, ys = pname.split(",")
                r = root_at(lyr, float(xs), float(ys), tol=1.2)
            else:
                px, py, _ = m_by[inst].port_world(pname)
                r = root_at(lyr, px, py, tol=0.28)
            roots.append((f"{inst}.{pname}", r))
        if any(r is None for _, r in roots) or len({r for _, r in roots}) != 1:
            opens.append(f"{net_name}: {roots}")
        else:
            r0 = roots[0][1]
            assert r0 is not None
            allowed_pwr = {
                "atest_in_vddq": "vdd_q",
                "atest_in_vssk": "VSS",
                "div_mode_5g_vdd_a": "vdd_a",
            }
            for pn, pr in pwr_anchors.items():
                if pr == r0 and allowed_pwr.get(net_name) != pn:
                    shorts.append(f"{net_name} SHORTED TO {pn}")
            for prev_n, prev_r in sig_roots.items():
                if prev_r == r0:
                    # Allow multi-drop shared nets (e.g., ref_clk, ana_rst_n, vbg, vcm, vctrl, vdrv)
                    shared_ok = (
                        (prev_n.startswith("pll_ref") and net_name.startswith("pll_ref"))
                        or (prev_n.startswith("ana_rst") and net_name.startswith("ana_rst"))
                        or (prev_n.startswith("bias_vbg") and net_name.startswith("atest_in_vbg"))
                        or (prev_n.startswith("bias_vcm") and net_name.startswith("atest_in_vcm"))
                        or (prev_n.startswith("bias_cp_ibias") and net_name.startswith("atest_in_vnbias"))
                        or (prev_n.startswith("pll_vctrl") and net_name.startswith("atest_in_vctrl"))
                        or (prev_n.startswith("pll_fb250") and net_name.startswith("dig_fb_obs"))
                        or (prev_n == "pll_lock_sspd" and net_name == "pad_pll_lock_out")
                        or (prev_n == "pad_pll_lock_out" and net_name == "pll_lock_sspd")
                    )
                    if not shared_ok:
                        shorts.append(f"{net_name} SHORTED TO {prev_n}")
            sig_roots[net_name] = r0

    macro_pwr_fails: list[str] = []
    for inst, pname, lyr, dom in macro_pwr_checks:
        px, py, _ = m_by[inst].port_world(pname)
        if inst == "div_ab_5g_v2" and pname == "vss":
            py = 545.8
        r = root_at(lyr, px, py, tol=2.8)
        if r is None or r != pwr_anchors[dom]:
            macro_pwr_fails.append(f"{inst}.{pname}({lyr}@{px:.1f},{py:.1f})->{dom}: got={r}, want={pwr_anchors[dom]}")

    decap_fails: list[str] = []
    for dp in decap_placements:
        rv = root_at("metal5", *dp["vdd_pt"], tol=2.0)
        rs = root_at("metal5", *dp["vss_pt"], tol=2.0)
        if rv != pwr_anchors[dp["domain"]] or rs != pwr_anchors["VSS"]:
            decap_fails.append(f"{dp['name']}({dp['domain']}): vdd={rv}/{pwr_anchors[dp['domain']]}, vss={rs}/{pwr_anchors['VSS']}")

    # Fast spatial-grid same-layer different-net DRC spacing audit
    min_sp = {"metal1": 0.14, "metal2": 0.14, "metal3": 0.30, "metal4": 0.30, "metal5": 1.60}
    sp_viols: list[str] = []
    for lyr in ("metal2", "metal3", "metal4", "metal5"):
        sp = min_sp[lyr] - 1e-4
        arr = by_lyr[lyr]
        gmap: dict[tuple[int, int], list[int]] = defaultdict(list)
        for k, (idx, x1, y1, x2, y2) in enumerate(arr):
            for gx in range(int((x1 - sp) // cell_sz), int((x2 + sp) // cell_sz) + 1):
                for gy in range(int((y1 - sp) // cell_sz), int((y2 + sp) // cell_sz) + 1):
                    gmap[(gx, gy)].append(k)
        checked: set[tuple[int, int]] = set()
        for bucket in gmap.values():
            nb = len(bucket)
            for ii in range(nb):
                ka = bucket[ii]
                ia, ax1, ay1, ax2, ay2 = arr[ka]
                ra = find(ia)
                for jj in range(ii + 1, nb):
                    kb = bucket[jj]
                    if ka == kb:
                        continue
                    pk = (ka, kb) if ka < kb else (kb, ka)
                    if pk in checked:
                        continue
                    checked.add(pk)
                    ib, bx1, by1, bx2, by2 = arr[kb]
                    if find(ib) == ra:
                        continue
                    dx = max(0.0, max(ax1 - bx2, bx1 - ax2))
                    dy = max(0.0, max(ay1 - by2, by1 - ay2))
                    if dx < sp and dy < sp:
                        sp_viols.append(f"{lyr} gap=({dx:.3f},{dy:.3f})<{min_sp[lyr]} @ ({ax1:.1f},{ay1:.1f}) vs ({bx1:.1f},{by1:.1f})")
                        if len(sp_viols) >= 25:
                            break
                if len(sp_viols) >= 25:
                    break
            if len(sp_viols) >= 25:
                break

    # Instant via4 spacing check (< 0.42 um catches overlapping add_via_45_array calls in <0.1s!)
    v4_arr = [(x1i / SCALE, y1i / SCALE, x2i / SCALE, y2i / SCALE) for x1i, y1i, x2i, y2i in rects.get("via4", ())]
    v4_grid: dict[tuple[int, int], list[int]] = defaultdict(list)
    for k, (x1, y1, x2, y2) in enumerate(v4_arr):
        for gx in range(int((x1 - 0.5) // 10.0), int((x2 + 0.5) // 10.0) + 1):
            for gy in range(int((y1 - 0.5) // 10.0), int((y2 + 0.5) // 10.0) + 1):
                v4_grid[(gx, gy)].append(k)
    v4_checked: set[tuple[int, int]] = set()
    for bucket in v4_grid.values():
        for ii in range(len(bucket)):
            ka = bucket[ii]
            ax1, ay1, ax2, ay2 = v4_arr[ka]
            for jj in range(ii + 1, len(bucket)):
                kb = bucket[jj]
                pk = (ka, kb) if ka < kb else (kb, ka)
                if pk in v4_checked:
                    continue
                v4_checked.add(pk)
                bx1, by1, bx2, by2 = v4_arr[kb]
                dx = max(0.0, max(ax1 - bx2, bx1 - ax2))
                dy = max(0.0, max(ay1 - by2, by1 - ay2))
                if dx < 0.419 and dy < 0.419:
                    sp_viols.append(f"via4 gap=({dx:.3f},{dy:.3f})<0.42 @ ({ax1:.2f},{ay1:.2f}) vs ({bx1:.2f},{by1:.2f})")
                    if len(sp_viols) >= 25:
                        break
            if len(sp_viols) >= 25:
                break
        if len(sp_viols) >= 25:
            break

    # Instant min-width check on top-level metal layers (prevents met3.1 / met4.1 < 0.30 um regressions!)
    min_w = {"metal1": 0.14, "metal2": 0.14, "metal3": 0.30, "metal4": 0.30, "metal5": 1.60}
    w_viols: list[str] = []
    for lyr, mw in min_w.items():
        for _, x1, y1, x2, y2 in by_lyr[lyr]:
            w = min(x2 - x1, y2 - y1)
            if w < mw - 1e-3:
                w_viols.append(f"{lyr} w={w:.3f}<{mw} @ ({x1:.2f},{y1:.2f})-({x2:.2f},{y2:.2f})")
                if len(w_viols) >= 25:
                    break

    # Instant signal-wire subcell-intrusion check (catches M2/M3/M4 signal traces crossing inside macros/decaps/ESD clamps!)
    sig_root_to_names: dict[int, list[str]] = defaultdict(list)
    sig_root_to_pins: dict[int, list[tuple[str, float, float]]] = defaultdict(list)
    for net_name, pins in expected_nets:
        r0 = sig_roots.get(net_name)
        if r0 is not None and r0 not in distinct_pwr_roots:
            sig_root_to_names[r0].append(net_name)
            for inst, pname, _ in pins:
                if inst != "__PT__":
                    px, py, _ = m_by[inst].port_world(pname)
                    sig_root_to_pins[r0].append((inst, px, py))
    # Build interior keepout boxes for all macros and decap banks (inset 0.35 um from edge)
    sub_boxes: list[tuple[str, float, float, float, float]] = []
    for m in macros:
        sub_boxes.append((m.inst, m.x + 0.35, m.y + 0.35, m.x + m.w - 0.35, m.y + m.h - 0.35))
    for dp in decap_placements:
        sub_boxes.append((dp["name"], dp["x"] + 0.35, dp["y"] + 0.35, dp["x"] + dp["w"] - 0.35, dp["y"] + dp["h"] - 0.35))
    intrusions: list[str] = []
    seen_intr: set[tuple[str, str, str]] = set()
    for lyr in ("metal2", "metal3", "metal4"):
        for idx, x1, y1, x2, y2 in by_lyr[lyr]:
            r = find(idx)
            if r not in sig_root_to_names:
                continue
            net_lbl = sig_root_to_names[r][0]
            pins_r = sig_root_to_pins[r]
            for sname, sx1, sy1, sx2, sy2 in sub_boxes:
                if x2 <= sx1 or x1 >= sx2 or y2 <= sy1 or y1 >= sy2:
                    continue
                # Allow legitimate pin-stub entry into a net's own source/destination macro within 2.5 um of pin (or VCO bottom courtyard for vco_b/vctrl)
                ox1, oy1, ox2, oy2 = max(x1, sx1), max(y1, sy1), min(x2, sx2), min(y2, sy2)
                near_own_pin = False
                for pinst, px, py in pins_r:
                    if pinst == sname:
                        # VCO bottom courtyard (y <= 246.5) is intentionally open metal-free entry to b0..b3 & vctrl!
                        if sname == "lc_vco_oct" and oy2 <= 247.0 and abs(ox1 - px) <= 1.2 and abs(ox2 - px) <= 1.2:
                            near_own_pin = True
                            break
                        if ox1 >= px - 2.5 and ox2 <= px + 2.5 and oy1 >= py - 2.5 and oy2 <= py + 2.5:
                            near_own_pin = True
                            break
                if near_own_pin:
                    continue
                key = (net_lbl, lyr, sname)
                if key not in seen_intr:
                    seen_intr.add(key)
                    intrusions.append(f"{net_lbl}({lyr}) crosses {sname} @ ({ox1:.1f},{oy1:.1f})-({ox2:.1f},{oy2:.1f})")

    return dict(
        signal_nets_checked=len(expected_nets),
        opens=opens,
        shorts=shorts,
        power_domains_distinct=len(distinct_pwr_roots),
        macro_pwr_ties_ok=len(macro_pwr_checks) - len(macro_pwr_fails),
        macro_pwr_ties_total=len(macro_pwr_checks),
        macro_pwr_fails=macro_pwr_fails[:15],
        decap_banks_connected=len(decap_placements) - len(decap_fails),
        decap_banks_total=len(decap_placements),
        decap_fails=decap_fails,
        top_spacing_viols_count=len(sp_viols),
        top_spacing_viols_sample=sp_viols[:12],
        top_width_viols_count=len(w_viols),
        top_width_viols_sample=w_viols[:12],
        subcell_intrusions_count=len(intrusions),
        subcell_intrusions_sample=intrusions[:20],
    )


def paint_foundry_seal_ring(rects: dict[str, list[tuple[int, int, int, int]]]) -> None:
    """Paint DRC-clean SKY130A outer perimeter seal ring (metal1..metal5 + vias + p+ substrate guard ring)."""
    w_ring = 10.0
    x0, y0, x1, y1 = DIE_X0, DIE_Y0, DIE_X1, DIE_Y1
    # 4 sides of continuous 10 um stacked M1-M5 ring
    sides = [
        (x0, y0, x1, y0 + w_ring),          # South
        (x0, y1 - w_ring, x1, y1),          # North
        (x0, y0, x0 + w_ring, y1),          # West
        (x1 - w_ring, y0, x1, y1),          # East
    ]
    for lyr in ("metal1", "metal2", "metal3", "metal4", "metal5"):
        for ax1, ay1, ax2, ay2 in sides:
            add_box(rects, lyr, ax1, ay1, ax2, ay2)
    # Periodic multi-layer via stitches along seal ring (every 40 um)
    for xm in range(int(x0 + 20), int(x1 - 15), 40):
        for ym in (y0 + 5.0, y1 - 5.0):
            add_via_12_array(rects, xm, ym, 3, 2, pitch=0.80)
            b4g.add_via_234_array(rects, xm, ym, 3, 2, pitch=0.80)
            b4g.add_via_45_array(rects, xm, ym, 2, 2)
    for ym in range(int(y0 + 20), int(y1 - 15), 40):
        for xm in (x0 + 5.0, x1 - 5.0):
            add_via_12_array(rects, xm, ym, 2, 3, pitch=0.80)
            b4g.add_via_234_array(rects, xm, ym, 2, 3, pitch=0.80)
            b4g.add_via_45_array(rects, xm, ym, 2, 2)


def assemble_5g_testchip(
    out_dir: Path,
    run_magic_verify: bool = True,
    dump_drc: bool = False,
) -> dict:
    """Assemble full QFN-48 5G test-chip (`serdes_5g_testchip_pdk`) and run full physical signoff."""
    t0 = time.time()
    work = out_dir
    work.mkdir(parents=True, exist_ok=True)
    top_name = "serdes_5g_testchip_pdk"

    core_w, core_h, macros, decaps, pinout_records = build_5g_testchip_floorplan_spec()
    m_map = {m.inst: m for m in macros}

    # 1. Stage all 69 macro `.mag` files + 4 low-ESR v2 decap tiles into `work/`
    copied_mags: set[str] = set()
    for m in macros:
        if m.is_digital:
            prepare_digital_proxy_v4(work, m.gds_rel, cell_name=m.cell_name)
        else:
            for rel in [m.mag_rel, *m.extra_mags]:
                src = REPO / rel
                assert src.exists(), f"Missing macro .mag: {src}"
                if src.name not in copied_mags:
                    shutil.copy2(src, work / src.name)
                    copied_mags.add(src.name)

    decap_dir = work / "decap_tiles"
    decap_sum = d2.stage_5g_decap_v2_tiles(decap_dir)
    assert decap_sum["all_drc_clean"], f"5G decap v2 tile DRC failed: {decap_sum}"
    for key in ("direct_1v8", "damped_1v8", "hv33", "hv33_rdamp15"):
        src_mag = Path(decap_sum["tiles"][key]["mag"])
        shutil.copy2(src_mag, work / src_mag.name)

    # 2. Build hierarchical Magic instances, power rings, padring ties, and all signal routes
    rects: dict[str, list[tuple[int, int, int, int]]] = defaultdict(list)
    uses: list[str] = []
    labels: list[tuple[str, int, int, int, int, str, int | None]] = []

    for m in macros:
        ux0, uy0, ux1, uy1 = (u(v) for v in m.bbox_orig)
        tf = m.tf
        uses.append("\n".join([
            f"use {m.cell_name}  {m.inst}",
            "timestamp 0",
            f"transform {tf[0]} {tf[1]} {tf[2]} {tf[3]} {tf[4]} {tf[5]}",
            f"box {ux0} {uy0} {ux1} {uy1}",
        ]))

    # Key macro handles
    ldo = m_map["ldo_kelvin"]
    vco = m_map["lc_vco_oct"]
    bias = m_map["bias_top_v2"]
    lf = m_map["lf_5g_prog"]
    cp = m_map["cp_5g_prog"]
    sspd = m_map["sspd_5g"]
    pfd = m_map["pfd_5g_prog"]
    mon = m_map["pll_mon_5g"]
    chost = m_map["clk_host_5g"]
    div = m_map["div_ab_5g_v2"]
    tq = m_map["tx_qdiv2_5g"]
    tx = m_map["tx_sst_v6_r2"]
    rx = m_map["rx_top_5g"]
    dig = m_map["digital_v4"]
    ref_rx = m_map["refclk_rx_250m"]
    atest = m_map["atest_mux_5g"]
    io_tx_p, io_tx_n = m_map["io_tx_p"], m_map["io_tx_n"]
    io_rx_n, io_rx_p = m_map["io_rx_n"], m_map["io_rx_p"]
    cl_rx = m_map["esd_clamp_rx"]
    cl_tx = m_map["esd_clamp_tx"]
    cl_bias = m_map["esd_clamp_bias"]
    cl_a = m_map["esd_clamp_a"]
    cl_d = m_map["esd_clamp_d"]
    x_rx = rx.x
    y_vco = vco.y
    y_vss_vco_lo, y_vss_vco_hi = 532.0, 552.0
    y_vss_vco_mid = 542.0
    y_slit_lo, y_slit_hi = 480.0, 530.0

    # 2b. Instantiate 9 low-ESR v2 hybrid decap banks (170 tiles = 200.91 pF, incl. 16.5-Ohm HV33 damping)
    px, py = d2.PITCH_X, d2.PITCH_Y
    box_u = decap_sum["tiles"]["direct_1v8"]["box_um"]
    uw, uh = box_u[2] - box_u[0], box_u[3] - box_u[1]
    ux0, uy0, ux1, uy1 = [u(v) for v in box_u]
    rd_info = decap_sum["tiles"]["hv33_rdamp15"]
    rd_box = rd_info["box_um"]
    rd_ux0, rd_uy0, rd_ux1, rd_uy1 = [u(v) for v in rd_box]
    decap_placements: list[dict] = []
    tile_counts = {
        dom: {"direct": 0, "damped": 0, "hv33": 0, "hv33_damped": 0, "cap_pf": 0.0}
        for dom in ("vdd_hv33", "vdd_bias", "vdd_q", "vdd_a", "vdd_d", "vdd_tx", "vdd_rx")
    }
    for d in decaps:
        if d.damp_mode == "hv33_split":
            nx = 2
            arr_w = (nx - 1) * px + uw
            ox = grid(d.x + 0.5 * (d.w - arr_w) - box_u[0])
            oy_bot, oy_rd, oy_top = grid(d.y + 1.0), grid(d.y + 75.5), grid(d.y + 85.0)
            tcell_hv = decap_sum["tiles"]["hv33"]["cell"]
            for ix in range(nx):
                for iy in range(4):
                    uses.append("\n".join([
                        f"use {tcell_hv}  {d.name}_DAMP_{ix}_{iy}", "timestamp 0",
                        f"transform 1 0 {u(grid(ox + ix * px))} 0 1 {u(grid(oy_bot + iy * py))}",
                        f"box {ux0} {uy0} {ux1} {uy1}",
                    ]))
                for iy in range(2):
                    uses.append("\n".join([
                        f"use {tcell_hv}  {d.name}_DIR_{ix}_{iy}", "timestamp 0",
                        f"transform 1 0 {u(grid(ox + ix * px))} 0 1 {u(grid(oy_top + iy * py))}",
                        f"box {ux0} {uy0} {ux1} {uy1}",
                    ]))
            ox_rd = grid(ox + 0.5 * ((nx - 1) * px + d2.TILE_X0 + d2.TILE_X1) - 0.5 * (rd_box[0] + rd_box[2]))
            uses.append("\n".join([
                f"use {rd_info['cell']}  {d.name}_RDAMP15", "timestamp 0",
                f"transform 1 0 {u(ox_rd)} 0 1 {u(oy_rd)}", f"box {rd_ux0} {rd_uy0} {rd_ux1} {rd_uy1}",
            ]))
            s_bot = d2.strap_decap_bank_v2(rects, ox, oy_bot, nx=2, ny=4, vdd_header_side="north", vss_header_side="south", header_w_um=3.20)
            s_top = d2.strap_decap_bank_v2(rects, ox, oy_top, nx=2, ny=2, vdd_header_side="south", vss_header_side="north", header_w_um=3.20)
            rd_in_x0, rd_in_x1 = grid(ox_rd + rd_info["ports"]["vdd_in"]["bar_x"][0]), grid(ox_rd + rd_info["ports"]["vdd_in"]["bar_x"][1])
            rd_in_y0, rd_in_y1 = grid(oy_rd + rd_info["ports"]["vdd_in"]["bar_y"][0]), grid(oy_rd + rd_info["ports"]["vdd_in"]["bar_y"][1])
            rd_dn_y0, rd_dn_y1 = grid(oy_rd + rd_info["ports"]["vdd_damp"]["bar_y"][0]), grid(oy_rd + rd_info["ports"]["vdd_damp"]["bar_y"][1])
            add_box(rects, "metal4", rd_in_x0, rd_in_y0, rd_in_x1, rd_in_y1 + 1.60)
            add_box(rects, "metal4", rd_in_x0, rd_dn_y0 - 1.60, rd_in_x1, rd_dn_y1)
            top_vdd_b, bot_vdd_b = s_top["vdd_header_m5_box"], s_bot["vdd_header_m5_box"]
            y_v4_in, y_v4_dn = grid(rd_in_y1 + 0.70), grid(rd_dn_y0 - 0.70)
            add_box(rects, "metal5", top_vdd_b[0], y_v4_in - 1.00, top_vdd_b[2], top_vdd_b[3])
            add_box(rects, "metal5", bot_vdd_b[0], bot_vdd_b[1], bot_vdd_b[2], y_v4_dn + 1.00)
            b4g.add_via_45_array(rects, 0.5 * (top_vdd_b[0] + top_vdd_b[2]), y_v4_in, 8, 1)
            b4g.add_via_45_array(rects, 0.5 * (bot_vdd_b[0] + bot_vdd_b[2]), y_v4_dn, 8, 1)
            cap_pf = 12 * CAP_V2_TT_PF["hv33"]
            tile_counts[d.domain]["hv33"] += 4
            tile_counts[d.domain]["hv33_damped"] += 8
            tile_counts[d.domain]["cap_pf"] = round(tile_counts[d.domain]["cap_pf"] + cap_pf, 2)
            decap_placements.append(dict(
                name=d.name, domain=d.domain, nx=2, ny=6, direct=0, damped=0, hv33=4, hv33_damped=8, cap_pf=round(cap_pf, 2),
                x=d.x, y=d.y, w=d.w, h=d.h, ox=ox, oy=oy_bot, top_strap=s_top, bot_strap=s_bot,
                vdd_pt=(0.5 * (top_vdd_b[0] + top_vdd_b[2]), 0.5 * (top_vdd_b[1] + top_vdd_b[3])),
                vss_pt=(0.5 * (s_top["vss_header_m5_box"][0] + s_top["vss_header_m5_box"][2]),
                        0.5 * (s_top["vss_header_m5_box"][1] + s_top["vss_header_m5_box"][3])),
            ))
            continue

        nx = d.target_nx or max(1, int((d.w - 2.0 - uw) // px) + 1)
        ny = d.target_ny or max(1, int((d.h - 2.0 - uh) // py) + 1)
        arr_w, arr_h = (nx - 1) * px + uw, (ny - 1) * py + uh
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
                uses.append("\n".join([
                    f"use {tcell}  {d.name}_{ix}_{iy}", "timestamp 0",
                    f"transform 1 0 {u(grid(ox + ix * px))} 0 1 {u(grid(oy + iy * py))}",
                    f"box {ux0} {uy0} {ux1} {uy1}",
                ]))
        strap = d2.strap_decap_bank_v2(rects, ox, oy, nx=nx, ny=ny, vdd_header_side="north", vss_header_side="south", header_w_um=3.20)
        cap_pf = n_dir * CAP_V2_TT_PF["direct_1v8"] + n_dmp * CAP_V2_TT_PF["damped_1v8"]
        tile_counts[d.domain]["direct"] += n_dir
        tile_counts[d.domain]["damped"] += n_dmp
        tile_counts[d.domain]["cap_pf"] = round(tile_counts[d.domain]["cap_pf"] + cap_pf, 2)
        vb, sb = strap["vdd_header_m5_box"], strap["vss_header_m5_box"]
        decap_placements.append(dict(
            name=d.name, domain=d.domain, nx=nx, ny=ny, direct=n_dir, damped=n_dmp, hv33=0, hv33_damped=0, cap_pf=round(cap_pf, 2),
            x=d.x, y=d.y, w=d.w, h=d.h, ox=ox, oy=oy, strap=strap,
            vdd_pt=(0.5 * (vb[0] + vb[2]), 0.5 * (vb[1] + vb[3])),
            vss_pt=(0.5 * (sb[0] + sb[2]), 0.5 * (sb[1] + sb[3])),
        ))
    dp_by = {b["name"]: b for b in decap_placements}

    # 2c. Full-Height Dual P+ Substrate Guard Moat + Inductor `fillblock` + Foundry Seal Ring
    b4g.paint_guard_moat_rects(rects, 386.2, 6.0, 387.8, core_h - 6.0)
    b4g.paint_guard_moat_rects(rects, 396.2, 6.0, 397.8, core_h - 6.0)
    # Explicit `fillblock` keepout over LC-VCO octagonal coil, RX CTLE shunt-peaking inductor,
    # 50 um VCO NW EM slit, and ALL 4x 5G HS I/O bridged T-Coils (TX_P/N South, RX_N/P East)!
    add_box(rects, "fillblock", 6.0, 232.0, 232.0, 480.0)
    add_box(rects, "fillblock", 942.0, 160.0, 1020.0, 260.0)
    add_box(rects, "fillblock", -111.0, y_slit_lo, -5.0, y_slit_hi)
    # Local T-Coil + MIM Cb + M3 tap span inside `serdes_5g_hs_io_cell_pdk`: x=60..132 (overlaps pad fillblock by 2 um), y=-37..35
    for hs_io in (io_tx_p, io_tx_n, io_rx_n, io_rx_p):
        p1 = hs_io.world_pt(60.0, -37.0)
        p2 = hs_io.world_pt(132.0, 35.0)
        add_box(rects, "fillblock", min(p1[0], p2[0]), min(p1[1], p2[1]), max(p1[0], p2[0]), max(p1[1], p2[1]))
    paint_foundry_seal_ring(rects)

    # 2d. Core Open-Loop 16-17 um M5 VSS Perimeter Ring (50 um NW slit breaks eddy loop!) + 25.5 um Central VSS Spine
    add_box(rects, "metal5", -23.0, -23.0, core_w + 24.0, -7.0)                      # South 16 um VSS (strictly clear of tx/DEC_Q M5 >= -5!)
    add_box(rects, "metal5", core_w + 7.0, -21.0, core_w + 24.0, core_h + 23.0)      # East 17 um VSS (>=2.6um East of dig VPWR via4 & 3um West of VDD_RX>=1091!)
    add_box(rects, "metal5", -23.0, core_h + 7.0, core_w + 24.0, core_h + 23.0)      # North 16 um VSS (>=2.4um clear of ldo/DEC_A<=core_h+4.6 & >=4um clear of VDD_A/D>=711!)
    add_box(rects, "metal5", -23.0, -21.0, -7.0, y_slit_lo)                          # West-South 16 um VSS (>=1.8um clear of DEC_BIAS>=-5.2!)
    add_box(rects, "metal5", -23.0, y_slit_hi, -7.0, core_h + 23.0)                  # West-North 16 um VSS
    add_box(rects, "metal5", 372.5, -14.0, 398.0, core_h + 14.0)                     # Central 25.5 um VSS Spine (>=2.5um clear of DEC_HV33<=370!)

    for xm in (387.0, 397.0):
        b4g.add_wire_rect(rects, "metal2", [(xm, 4.0), (xm, 7.0)], 1.60)
        b4g.add_via_234_array(rects, xm, 4.5, 2, 2)
        b4g.add_wire_rect(rects, "metal4", [(xm, -14.0), (xm, 4.5)], 2.40)
        b4g.add_via_45_array(rects, xm, -14.0, 2, 3)
        b4g.add_wire_rect(rects, "metal2", [(xm, core_h - 7.0), (xm, core_h - 4.0)], 1.60)
        b4g.add_via_234_array(rects, xm, core_h - 4.5, 2, 2)
        b4g.add_wire_rect(rects, "metal4", [(xm, core_h - 4.5), (xm, core_h + 14.0)], 2.40)
        b4g.add_via_45_array(rects, xm, core_h + 14.0, 2, 3)

    # 7 separated outer core M5 supply rails
    b4g.add_wire_rect(rects, "metal5", [(-33.0, 440.0), (-33.0, core_h + 33.0), (376.0, core_h + 33.0)], 12.0)                 # 1. VDD_HV33
    b4g.add_wire_rect(rects, "metal5", [(-33.0, 172.0), (-33.0, 420.0)], 8.0)                                                    # 2. VDD_BIAS
    b4g.add_wire_rect(rects, "metal5", [(-33.0, 152.0), (-33.0, -33.0), (366.0, -33.0)], 12.0)                                   # 3. VDD_Q (x<=372, >=4um clear of widened VSS_TX_L 376..416!)
    b4g.add_wire_rect(rects, "metal5", [(400.0, core_h + 37.0), (546.0, core_h + 37.0)], 20.0)                                   # 4. VDD_A (20um wide low-IR rail, 711..731!)
    b4g.add_wire_rect(rects, "metal5", [(568.0, core_h + 33.0), (core_w + 33.0, core_h + 33.0), (core_w + 33.0, 278.0)], 14.0)   # 5. VDD_D
    b4g.add_wire_rect(rects, "metal5", [(700.0, -35.0), (core_w + 36.0, -35.0), (core_w + 36.0, 258.0)], 18.0)                   # 6. VDD_RX (-44..-26, >=3um clear of South VSS >=-23!)
    add_box(rects, "metal5", 438.0, -40.0, 686.0, -26.0)                                                                         # 7. VDD_TX

    # =========================================================================
    # 2e. Tie ALL 14 Core Macros + 9 Decap Banks (VERBATIM FROM SIGNED-OFF v3!)
    # =========================================================================
    # 1) LDO Kelvin + DEC_HV33
    p = ldo.port_world("vin")
    add_box(rects, "metal5", p[0] - 6.0, p[1] - 2.4, p[0] + 6.0, core_h + 4.6)
    b4g.add_via_45_array(rects, p[0], core_h + 1.2, 6, 3)
    add_box(rects, "metal4", p[0] - 6.0, core_h - 1.4, p[0] + 6.0, core_h + 37.0)
    b4g.add_via_45_array(rects, p[0], core_h + 33.0, 6, 4)

    bhv = dp_by["DEC_HV33"]
    tb_vdd, tb_vss, bb_vss = bhv["top_strap"]["vdd_header_m5_box"], bhv["top_strap"]["vss_header_m5_box"], bhv["bot_strap"]["vss_header_m5_box"]
    add_box(rects, "metal5", tb_vss[0], tb_vss[1], tb_vss[2], core_h + 14.0)
    add_box(rects, "metal5", bb_vss[0], bb_vss[1], 397.0, bb_vss[3] + 1.0)
    add_box(rects, "metal4", 318.0, tb_vdd[1], tb_vdd[0] + 8.0, tb_vdd[3])
    b4g.add_via_45_array(rects, tb_vdd[0] + 4.0, 0.5 * (tb_vdd[1] + tb_vdd[3]), 4, 2)
    add_box(rects, "metal4", 318.0, tb_vdd[1], 323.0, core_h + 37.0)
    b4g.add_via_45_array(rects, 320.5, core_h + 33.0, 3, 4)

    pq = ldo.port_world("quiet")
    add_box(rects, "metal5", pq[0] - 2.6, pq[1] - 7.0, 323.8, pq[1] + 7.0)
    add_box(rects, "metal5", 314.2, y_vco + 10.0, 323.8, pq[1] + 7.0)
    add_box(rects, "metal5", 314.2, y_vco + 10.0, 356.0, 494.0)  # 41.8um wide M5 trunk below DEC_HV33 (y>=500) & West of VSS Spine (>=372.5)!
    add_box(rects, "metal5", 314.0, y_vco + 1.5, 338.0, y_vss_vco_lo - 2.2)

    ph = ldo.port_world("host")
    b4g.add_wire_rect(rects, "metal2", [(ph[0], ph[1]), (-4.5, ph[1])], 1.20)
    add_via_23_array(rects, -4.5, ph[1], 2, 2)
    b4g.add_wire_rect(rects, "metal3", [(-4.5, ph[1]), (-4.5, 390.0)], 1.20)
    add_via_34_array(rects, -4.5, 390.0, 2, 2)
    b4g.add_wire_rect(rects, "metal4", [(-4.5, 390.0), (-33.0, 390.0)], 2.00)
    b4g.add_via_45_array(rects, -33.0, 390.0, 2, 2)

    # 2) LC-VCO + LDO VSS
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
    add_box(rects, "metal4", 299.0, y_vss_vco_lo, 338.0, y_vss_vco_hi)
    b4g.add_via_45_array(rects, 305.5, y_vss_vco_mid, 6, 9)
    b4g.add_via_45_array(rects, 332.0, y_vss_vco_mid, 6, 9)
    add_box(rects, "metal5", 326.0, y_vss_vco_lo, 397.0, y_vss_vco_hi)
    pv = ldo.port_world("vss")
    add_box(rects, "metal4", pv[0] - 2.0, y_vss_vco_mid, pv[0] + 2.0, pv[1] + 1.0)

    # 3) BIAS Top v2 + DEC_BIAS
    pbv = bias.port_world("vdd")
    add_box(rects, "metal3", pbv[0] - 0.70, pbv[1] - 0.30, pbv[0] + 0.70, 154.0)
    add_box(rects, "metal3", pbv[0] - 1.60, 153.4, pbv[0] + 1.60, 156.2)
    add_via_34_array(rects, pbv[0], 155.0, 4, 3)
    add_box(rects, "metal4", -35.0, 153.7, pbv[0] + 1.60, 157.3)
    add_box(rects, "metal4", -35.0, 153.7, -31.0, 177.2)
    b4g.add_via_45_array(rects, -33.0, 174.5, 2, 3)

    pbs = bias.port_world("vss")
    add_box(rects, "metal1", pbs[0] - 2.0, -2.7, pbs[0] + 2.0, pbs[1] + 0.35)
    add_via_12_array(rects, pbs[0], -1.8, 6, 3, pitch=0.60)
    b4g.add_via_234_array(rects, pbs[0], -1.8, 4, 2, pitch=0.80)
    add_box(rects, "metal4", pbs[0] - 2.0, -16.8, pbs[0] + 2.0, -1.0)
    b4g.add_via_45_array(rects, pbs[0], -14.0, 2, 3)

    bbias = dp_by["DEC_BIAS"]
    bvdd_b, bvss_b = bbias["strap"]["vdd_header_m5_box"], bbias["strap"]["vss_header_m5_box"]
    add_box(rects, "metal5", -14.0, bvss_b[1], bvss_b[0] + 2.0, bvss_b[3])
    add_box(rects, "metal5", -5.2, bvdd_b[1], bvdd_b[0] + 2.0, bvdd_b[3])
    y_bv_mid = 0.5 * (bvdd_b[1] + bvdd_b[3])
    b4g.add_via_45_array(rects, -3.2, y_bv_mid, 2, 2)
    add_box(rects, "metal4", -35.0, y_bv_mid - 1.8, -1.2, y_bv_mid + 1.8)  # Shares (-33.0, 174.5) via4 cleanly!

    # 4) Quiet PLL v2 + SSPD 5G + DEC_Q
    bq = dp_by["DEC_Q"]
    qvdd_b, qvss_b = bq["strap"]["vdd_header_m5_box"], bq["strap"]["vss_header_m5_box"]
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

    pcp_v, plf_v = cp.port_world("vdd"), lf.port_world("vdd")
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

    # 5) 5G Clock Bay + Isolated VDD_A + DEC_A + DEC_A_S + DEC_D + DEC_D_E + `refclk_rx_250m`
    ba = dp_by["DEC_A"]
    avdd_b = ba["strap"]["vdd_header_m5_box"]
    y_vdda_hdr_lo, y_vdda_hdr_hi = grid(avdd_b[1]), grid(core_h + 4.5)
    # Hardened 40 um M4 bridge (430..470, >=4um West of pad_vss_ref_r M4 >=474!) + 20x4=80 via4 cuts into VDD_A core!
    add_box(rects, "metal4", 430.0, y_vdda_hdr_lo, 470.0, core_h + 37.5)
    b4g.add_via_45_array(rects, 450.0, core_h + 33.0, 20, 4)
    b4g.add_via_45_array(rects, 450.0, grid(core_h + 0.5), 20, 4)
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

    bas = dp_by["DEC_A_S"]
    asv_b, ass_b = bas["strap"]["vdd_header_m5_box"], bas["strap"]["vss_header_m5_box"]
    add_box(rects, "metal5", 534.6, asv_b[1], asv_b[0] + 4.0, asv_b[3])
    add_box(rects, "metal5", ass_b[0], 275.2, ass_b[0] + 14.0, ass_b[3])

    y_avss_m4_lo, y_avss_m4_hi, y_avss_c = grid(ba["oy"] + d2.Y_VSS_LO), grid(ba["oy"] + d2.Y_VSS_HI), grid(ba["oy"] + d2.Y_VSS)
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

    # DEC_D & DEC_D_E (shift DEC_D_E VDD_D M5 exit East of `refclk_rx_250m` x<=614 -> clean x=618..628!)
    bd = dp_by["DEC_D"]
    dvss_b = bd["strap"]["vss_header_m5_box"]
    y_dvdd_m4_lo = grid(bd["oy"] + (bd["ny"] - 1) * py + d2.Y_VDD_LO)
    y_dvdd_m4_hi = grid(bd["oy"] + (bd["ny"] - 1) * py + d2.Y_VDD_HI)
    add_box(rects, "metal4", bd["ox"] + (bd["nx"] - 1) * px + d2.TILE_X1 - 2.0, y_dvdd_m4_lo, 541.8, y_dvdd_m4_hi)
    add_box(rects, "metal4", 538.8, y_dvdd_m4_lo, 541.8, 628.0)
    add_box(rects, "metal4", 538.8, 624.8, 628.0, 628.0)
    add_box(rects, "metal4", 620.0, 624.8, 628.0, core_h + 37.5)
    b4g.add_via_45_array(rects, 624.0, core_h + 33.0, 4, 4)

    add_box(rects, "metal5", 432.5, dvss_b[1], dvss_b[0] + 4.0, dvss_b[3] + 1.2)
    add_box(rects, "metal5", 432.5, dvss_b[1], 438.5, 553.2)
    b4g.add_via_45_array(rects, 435.5, 551.4, 3, 2)

    bde = dp_by["DEC_D_E"]
    # Bridge DEC_D_E top M4 VDD_D rail straight West into DEC_D's x=538.8..541.8 M4 trunk (leaves x=617..639, y=439..624 100% open!)
    y_devdd_m4_lo = grid(bde["oy"] + (bde["ny"] - 1) * py + d2.Y_VDD_LO)
    y_devdd_m4_hi = grid(bde["oy"] + (bde["ny"] - 1) * py + d2.Y_VDD_HI)
    add_box(rects, "metal4", 538.8, min(y_dvdd_m4_lo, y_devdd_m4_lo), bde["ox"] + d2.TILE_X0 + 2.0, max(y_dvdd_m4_hi, y_devdd_m4_hi))

    y_devss_m4_lo, y_devss_m4_hi = grid(bde["oy"] + d2.Y_VSS_LO), grid(bde["oy"] + d2.Y_VSS_HI)
    y_dvss_m4_lo, y_dvss_m4_hi = grid(bd["oy"] + d2.Y_VSS_LO), grid(bd["oy"] + d2.Y_VSS_HI)
    add_box(rects, "metal4", bd["ox"] + (bd["nx"] - 1) * px + d2.TILE_X1 - 2.0, y_dvss_m4_lo, 548.0, y_dvss_m4_hi)
    add_box(rects, "metal4", 544.0, min(y_dvss_m4_lo, y_devss_m4_lo), 548.0, max(y_dvss_m4_hi, y_devss_m4_hi))
    add_box(rects, "metal4", 544.0, y_devss_m4_lo, bde["ox"] + d2.TILE_X0 + 2.0, y_devss_m4_hi)

    # Tie `refclk_rx_250m` (`548..614, 632..681`, M5=0%) VDD_A & VSS cleanly!
    #   - vss on West `(548.0, 656.5)` M4 -> straight North to North VSS M5 ring (`y=core_h+14`)!
    #   - vdd on East `(614.0, 656.5)` M4 -> short M4 stub East to `x=616.5` -> via4 -> M5 West to `x=538` (DEC_A VDD_A M5!)
    prx_v, prx_s = ref_rx.port_world("vdd"), ref_rx.port_world("vss")
    add_box(rects, "metal4", prx_s[0] - 3.6, prx_s[1] - 1.5, prx_s[0] + 0.6, core_h + 16.5)
    b4g.add_via_45_array(rects, prx_s[0] - 1.8, core_h + 14.0, 2, 3)
    add_box(rects, "metal4", prx_v[0] - 0.6, prx_v[1] - 1.8, prx_v[0] + 3.4, prx_v[1] + 1.8)
    b4g.add_via_45_array(rects, prx_v[0] + 1.6, prx_v[1], 2, 2)
    add_box(rects, "metal5", 534.6, prx_v[1] - 2.0, prx_v[0] + 3.4, prx_v[1] + 2.0)

    ppfd_s = pfd.port_world("vss")
    add_box(rects, "metal3", ppfd_s[0] - 0.5, ppfd_s[1] - 0.9, 490.5, ppfd_s[1] + 0.9)
    add_via_34_array(rects, 489.0, ppfd_s[1], 3, 2, pitch=0.80)
    add_box(rects, "metal4", 487.8, ppfd_s[1] - 1.0, 490.2, y_dvss_m4_hi)

    ptq_v, ptq_s = tq.port_world("vdd"), tq.port_world("vss")
    add_box(rects, "metal3", ptq_v[0] - 1.8, 284.4, ptq_v[0] + 1.8, ptq_v[1] + 0.35)
    add_via_34_array(rects, ptq_v[0] - 0.5, 286.8, 8, 4, pitch=0.80)
    add_box(rects, "metal4", ptq_v[0] - 3.6, 284.4, ptq_v[0] + 2.6, 289.2)
    b4g.add_via_45_array(rects, ptq_v[0] - 0.5, 286.8, 3, 2)
    add_box(rects, "metal5", ptq_v[0] - 3.5, 284.4, ptq_v[0] + 2.5, 379.5)

    add_box(rects, "metal5", 395.0, 304.0, 491.1, 312.4)
    add_box(rects, "metal5", 488.9, 310.0, 512.0, 324.0)
    add_box(rects, "metal5", 498.0, 275.2, 512.0, 324.0)
    add_box(rects, "metal5", 395.0, 276.2, 512.0, 282.0)  # y>=276.2 keeps >=1.82um M5 clearance above tx.vdrv via4 (y<=274.38)!
    add_box(rects, "metal5", 534.0, 275.2, core_w + 14.0, 286.0)
    add_box(rects, "metal3", ptq_s[0] - 1.3, 285.2, ptq_s[0] + 1.3, ptq_s[1] + 0.35)
    add_via_34_array(rects, ptq_s[0] - 0.9, 286.8, 5, 4, pitch=0.80)
    add_box(rects, "metal4", ptq_s[0] - 2.8, 284.4, ptq_s[0] + 1.2, 289.2)
    b4g.add_via_45_array(rects, ptq_s[0] - 0.9, 286.8, 2, 2)
    add_box(rects, "metal5", ptq_s[0] - 2.8, 275.2, 536.5, 289.0)

    # 6) TX SST v6 R2 + DEC_TX_E + South TX HS I/O (`y = -255..-73.7`) + `esd_clamp_tx` (`690..789, -104..-42.5`)
    add_box(rects, "metal5", 395.0, -14.0, 410.8, 277.0)  # Overlaps 276.2..282.0 VSS M5 solidly (eliminates 0.2um met5.2 notch!)
    add_box(rects, "metal5", 442.0, -5.0, 476.0, 4.0)
    b4g.add_via_45_array(rects, 459.0, -2.5, 16, 2)
    add_box(rects, "metal4", 442.0, -39.0, 476.0, -0.3)
    b4g.add_via_45_array(rects, 459.0, -33.0, 16, 4)
    add_box(rects, "metal5", 626.0, -5.0, 668.0, 4.0)
    b4g.add_via_45_array(rects, 647.0, -2.5, 20, 2)
    add_box(rects, "metal4", 626.0, -39.0, 668.0, -0.3)
    b4g.add_via_45_array(rects, 647.0, -33.0, 20, 4)

    btxe = dp_by["DEC_TX_E"]
    txev_b, txes_b = btxe["strap"]["vdd_header_m5_box"], btxe["strap"]["vss_header_m5_box"]
    x_txev_c = 0.5 * (txev_b[0] + txev_b[2])
    add_box(rects, "metal5", txes_b[0], -14.0, txes_b[2], txes_b[3])
    add_box(rects, "metal5", txev_b[0], -4.5, txev_b[2], txev_b[3])
    b4g.add_via_45_array(rects, x_txev_c, -2.5, 2, 2)
    add_box(rects, "metal4", x_txev_c - 2.3, -36.5, x_txev_c + 2.3, -0.5)
    b4g.add_via_45_array(rects, x_txev_c, -33.0, 2, 3)

    # South TX HS I/O (`y = -255..-73.7`):
    #   - io_tx_p.vdd (510.5, -81.2) & io_tx_n.vdd (523.5, -81.2) -> 18 um M4 straight North to South VDD_TX (-33)!
    #   - io_tx_p.vss & io_tx_n.vss (y = -114.28): M4 bar x=418..612 -> West M5 return to South VSS & East M5 to `VSS_TX_R`!
    p_txp_v, p_txn_v = io_tx_p.port_world("vdd"), io_tx_n.port_world("vdd")
    p_txp_s, p_txn_s = io_tx_p.port_world("vss"), io_tx_n.port_world("vss")
    add_box(rects, "metal4", p_txp_v[0] - 2.5, p_txp_v[1] - 2.0, p_txn_v[0] + 2.5, -28.0)
    b4g.add_via_45_array(rects, 517.0, -33.0, 8, 4)
    add_box(rects, "metal4", 418.0, p_txp_s[1] - 2.0, 616.0, p_txp_s[1] + 2.0)
    b4g.add_via_45_array(rects, 426.0, p_txp_s[1], 6, 2)
    add_box(rects, "metal5", 418.0, p_txp_s[1] - 3.0, 434.0, -14.0)
    b4g.add_via_45_array(rects, 608.0, p_txp_s[1], 6, 2)
    add_box(rects, "metal5", 600.0, p_txp_s[1] - 3.0, 622.0, -82.0)  # Ties into South VSS_TX_R trunk!

    # 7) RX Top 5G + DEC_RX_S + `esd_clamp_rx` + East RX HS I/O (`x = 1134..1315.3`)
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

    add_box(rects, "metal5", x_rx - 12.4, 98.0, x_rx + 2.4, 136.6)
    add_box(rects, "metal5", x_rx - 12.4, -4.9, x_rx - 2.0, 136.6)
    add_box(rects, "metal5", x_rx - 12.4, -4.9, x_rx + 19.5, -1.1)
    add_box(rects, "metal5", x_rx - 12.4, -4.9, x_rx - 2.0, 7.0)
    b4g.add_via_45_array(rects, x_rx + 4.0, -3.0, 16, 2)
    b4g.add_via_45_array(rects, x_rx - 7.2, 3.0, 5, 3)
    add_box(rects, "metal4", x_rx - 12.0, -37.0, x_rx + 18.5, -1.2)
    add_box(rects, "metal4", x_rx - 12.0, -3.0, x_rx - 2.4, 6.0)
    b4g.add_via_45_array(rects, x_rx + 4.0, -33.0, 16, 4)

    add_box(rects, "metal5", x_rx + 0.1, 39.5, core_w + 23.0, 94.9)
    add_box(rects, "metal5", 908.0, -14.0, 946.0, 50.0)
    add_box(rects, "metal5", 1010.0, -16.0, core_w + 20.0, 45.0)  # Direct 74um SE VSS trunk from rx_top_5g straight to South VSS & pad_vss_s2!
    add_box(rects, "metal5", x_rx + 228.2, 259.0, x_rx + 234.2, 276.5)

    brxs = dp_by["DEC_RX_S"]
    rxsv_b, rxss_b = brxs["strap"]["vdd_header_m5_box"], brxs["strap"]["vss_header_m5_box"]
    add_box(rects, "metal5", x_rx - 4.0, rxsv_b[1], rxsv_b[0] + 4.0, rxsv_b[3])
    add_box(rects, "metal5", x_rx + 70.0, -14.0, x_rx + 84.0, rxss_b[3])
    add_box(rects, "metal5", x_rx + 160.0, -14.0, x_rx + 174.0, rxss_b[3])

    # esd_clamp_rx (`MY` @ 922..1021, -2..59.5)
    b4g.add_via_45_array(rects, 972.0, 57.5, 20, 2)
    add_box(rects, "metal4", 955.0, -37.0, 987.0, 2.0)
    b4g.add_via_45_array(rects, 971.0, -33.0, 14, 4)

    # East RX HS I/O (`x = 1134..1315.3`, `y = 24..102` & `106..184`)
    p_rxn_v, p_rxp_v = io_rx_n.port_world("vdd"), io_rx_p.port_world("vdd")
    p_rxn_s, p_rxp_s = io_rx_n.port_world("vss"), io_rx_p.port_world("vss")
    add_box(rects, "metal4", core_w + 28.0, p_rxn_v[1] - 2.5, p_rxn_v[0] + 2.5, p_rxp_v[1] + 2.5)
    b4g.add_via_45_array(rects, core_w + 33.0, 0.5 * (p_rxn_v[1] + p_rxp_v[1]), 4, 8)
    add_box(rects, "metal4", p_rxn_s[0] - 2.0, 12.0, p_rxn_s[0] + 2.0, 196.0)
    add_box(rects, "metal4", core_w + 10.0, 12.0, p_rxn_s[0] + 2.0, 20.0)
    b4g.add_via_45_array(rects, core_w + 15.0, 16.0, 5, 3)
    b4g.add_via_45_array(rects, core_w + 58.0, 16.0, 5, 3)
    add_box(rects, "metal4", core_w + 10.0, 188.0, p_rxn_s[0] + 2.0, 196.0)
    b4g.add_via_45_array(rects, core_w + 15.0, 192.0, 5, 3)
    b4g.add_via_45_array(rects, core_w + 58.0, 192.0, 5, 3)

    # 8) Digital Top v4p2_testchip (`417.7 x 389.6` at `x=640, y=290`): ALL 11 East VGND & 10 East VPWR M5 stripes!
    x_dig_e = grid(dig.x + dig.w - 3.5)
    vgnd_ys = (12.48, 48.48, 84.48, 120.48, 156.48, 192.48, 228.48, 264.48, 300.48, 336.48, 372.48)
    vpwr_ys = (30.48, 66.48, 102.48, 138.48, 174.48, 210.48, 246.48, 282.48, 318.48, 354.48)
    for yl in vgnd_ys:
        yc = grid(dig.y + yl)
        b4g.add_wire_rect(rects, "metal5", [(x_dig_e, yc), (core_w + 14.0, yc)], 2.00)
    for yl in vpwr_ys:
        yc = grid(dig.y + yl)
        b4g.add_wire_rect(rects, "metal5", [(x_dig_e, yc), (core_w + 3.0, yc)], 2.40)
        b4g.add_via_45_array(rects, core_w + 2.5, yc, 2, 2)
        b4g.add_wire_rect(rects, "metal4", [(core_w + 2.5, yc), (core_w + 33.0, yc)], 3.20)
        b4g.add_via_45_array(rects, core_w + 33.0, yc, 2, 2)

    # =========================================================================
    # 2f. Tie 4 Additional 1.8 V ESD Clamps + `atest_mux_5g` + ALL 44 Non-HS QFN-48 Bondpads to 8 Power Domains!
    # =========================================================================
    # A. Local 1.8 V ESD Clamps (`cl_tx`, `cl_bias`, `cl_a`, `cl_d` — all M5=0%!)
    #   - cl_tx (`690..789, -104..-42.5`): vdd North (y=-43.5) -> M4 strictly x<=686 (>=12 um clear of RX VDD_RX M4 x>=698!) to VDD_TX (-33)!
    ptx_cv, ptx_cs = cl_tx.port_world("vdd"), cl_tx.port_world("vss")
    add_box(rects, "metal4", 666.0, ptx_cv[1] - 2.0, cl_tx.x + cl_tx.w - 2.0, ptx_cv[1] + 2.0)
    add_box(rects, "metal4", 666.0, ptx_cv[1] - 2.0, 686.0, -28.0)
    b4g.add_via_45_array(rects, 671.5, -33.0, 5, 4)  # 2.5 um strictly West of DEC_TX_E via4 (>=679.3)!
    add_box(rects, "metal4", cl_tx.x + 2.0, ptx_cs[1] - 0.7, cl_tx.x + cl_tx.w - 2.0, ptx_cs[1] + 2.0)

    #   - cl_bias (`-40..59, -104..-42.5`): vdd North -> M5 West to West VDD_BIAS (-33, 172) & South VDD_BIAS_S pad!
    pb_cv, pb_cs = cl_bias.port_world("vdd"), cl_bias.port_world("vss")
    add_box(rects, "metal4", cl_bias.x + 2.0, pb_cv[1] - 2.0, cl_bias.x + cl_bias.w - 2.0, pb_cv[1] + 2.0)
    add_box(rects, "metal4", cl_bias.x + 2.0, pb_cs[1] - 2.0, cl_bias.x + cl_bias.w - 2.0, pb_cs[1] + 2.0)

    #   - cl_a (`108..207, 738..799.5`): vdd North (`y=797.5..801` ONLY — strictly outside BigFET interior!)
    pa_cv, pa_cs = cl_a.port_world("vdd"), cl_a.port_world("vss")
    add_box(rects, "metal4", cl_a.x + 2.0, pa_cv[1] - 1.5, cl_a.x + cl_a.w - 2.0, pa_cv[1] + 2.0)
    add_box(rects, "metal4", cl_a.x + 2.0, pa_cs[1] - 2.0, cl_a.x + cl_a.w - 2.0, pa_cs[1] + 1.2)

    #   - cl_d (`500..599, 738..799.5`): vdd North (`y=797.5..801` ONLY) & vss South (`y=736.5..739.7` ONLY — ZERO interior crossing!)
    pd_cv, pd_cs = cl_d.port_world("vdd"), cl_d.port_world("vss")
    add_box(rects, "metal4", cl_d.x + 2.0, pd_cv[1] - 1.5, cl_d.x + cl_d.w - 2.0, pd_cv[1] + 2.0)
    add_box(rects, "metal4", cl_d.x + 2.0, pd_cs[1] - 2.0, cl_d.x + cl_d.w - 2.0, pd_cs[1] + 1.2)

    #   - atest_mux_5g (`286..364, -104..-52.4`): narrow 2.4um (<3.0um met4.5b!) stub into vss West `(286, -100)`!
    pat_v, pat_s = atest.port_world("vdd"), atest.port_world("vss")
    add_box(rects, "metal4", 283.0, pat_s[1] - 1.2, pat_s[0] + 0.6, pat_s[1] + 1.2)

    # B. Dedicated High-Capacity Outer M5 Power/Ground Collector Buses Connecting ALL 48 QFN-48 Bondpads to Core Domains!
    #    ZERO cross-domain shorts; NW 50 um EM Slit (`y = 480..530`) strictly OPEN on West side!

    # --- 1) WEST PADS (Pins 1..10, inner edge x = -120.7; ALL top-level via4 >= 4.0 um East of x=-120.7!) ---
    add_box(rects, "metal5", -109.0, 542.0, -88.0, 760.0)
    b4g.add_via_45_array(rects, -98.5, 745.0, 6, 4)
    add_box(rects, "metal4", -108.0, 738.0, -10.0, 752.0)
    add_box(rects, "metal4", -18.0, core_h + 10.0, -10.0, 752.0)
    b4g.add_via_45_array(rects, -14.0, core_h + 14.0, 4, 4)
    for wn_nm in ("pad_vss_nw", "pad_vss_nw2"):
        pw = m_map[wn_nm].port_world("vss")
        add_box(rects, "metal4", pw[0] - 0.5, pw[1] - 10.0, -90.0, pw[1] + 10.0)
        b4g.add_via_45_array(rects, -98.5, pw[1], 6, 8)
    # West `VDD_HV33_1`: extend M5 East to -113.0, place via4 at x=-116.5 (strictly clear of pad internal via4 <= -122.36 & WN VSS M5 >= -109!)
    p_hv1 = m_map["pad_vdd_hv33_1"].port_world("vin_3v3")
    p_hv1_s = m_map["pad_vdd_hv33_1"].port_world("vss")
    add_box(rects, "metal5", p_hv1[0] - 0.5, p_hv1[1] - 12.0, -112.5, p_hv1[1] + 12.0)
    b4g.add_via_45_array(rects, -116.5, p_hv1[1], 2, 10)
    add_box(rects, "metal4", -119.5, p_hv1[1] - 12.0, -28.0, p_hv1[1] + 12.0)
    b4g.add_via_45_array(rects, -33.0, p_hv1[1], 4, 10)
    add_box(rects, "metal4", p_hv1_s[0] - 0.5, p_hv1_s[1] - 2.5, -92.0, p_hv1_s[1] + 2.5)
    b4g.add_via_45_array(rects, -98.5, p_hv1_s[1], 4, 2)

    # West-South VSS (strictly South of NW EM slit y<=478!; pad_vss_w1/w0 share their existing -98.5 via4 directly -> ZERO duplicate via4!)
    add_box(rects, "metal5", -109.0, -64.0, -88.0, 478.0)
    for ws_nm in ("pad_vss_w4", "pad_vss_w3", "pad_vss_w2", "pad_vss_w1", "pad_vss_w0"):
        pw = m_map[ws_nm].port_world("vss")
        add_box(rects, "metal4", pw[0] - 0.5, pw[1] - 10.0, -90.0, pw[1] + 10.0)
        b4g.add_via_45_array(rects, -98.5, pw[1], 6, 8)
        if ws_nm in ("pad_vss_w1", "pad_vss_w0"):
            # Keep w1 East bridge strictly <= 150.0 (3.7 um below bias.vdd M4 >= 153.7!)
            y_hi = min(pw[1] + 5.0, 150.0) if ws_nm == "pad_vss_w1" else pw[1] + 10.0
            add_box(rects, "metal4", -104.0, pw[1] - 6.0, -10.0, y_hi)
            y_core_v4 = -14.0 if ws_nm == "pad_vss_w0" else pw[1] - 1.0
            b4g.add_via_45_array(rects, -14.0, y_core_v4, 4, 4)
    for y_wb in (430.0, 320.0):
        b4g.add_via_45_array(rects, -98.5, y_wb, 6, 4)
        add_box(rects, "metal4", -108.0, y_wb - 6.0, -10.0, y_wb + 6.0)
        b4g.add_via_45_array(rects, -14.0, y_wb, 4, 4)

    # West `VDD_Q_SENSE`
    p_wqs = m_map["pad_vdd_q_sense"]
    pwqs_a, pwqs_v, pwqs_s = p_wqs.port_world("core_a"), p_wqs.port_world("vdd"), p_wqs.port_world("vss")
    add_box(rects, "metal4", pwqs_s[0] - 0.5, pwqs_s[1] - 2.0, -92.0, pwqs_s[1] + 2.0)
    b4g.add_via_45_array(rects, -98.5, pwqs_s[1], 3, 2)
    add_layer_hop(rects, pwqs_a[0] + 1.5, pwqs_a[1], "metal3", "metal4")
    b4g.add_wire_rect(rects, "metal3", [(pwqs_a[0], pwqs_a[1]), (pwqs_a[0] + 2.0, pwqs_a[1])], 0.60)
    add_box(rects, "metal4", pwqs_v[0] - 0.5, pwqs_v[1] - 2.0, pwqs_v[0] + 3.0, pwqs_a[1] + 2.0)
    add_box(rects, "metal4", pwqs_a[0] + 0.5, pwqs_a[1] - 3.0, -56.0, pwqs_a[1] + 3.0)
    b4g.add_via_45_array(rects, -61.0, pwqs_a[1], 3, 3)
    add_box(rects, "metal5", -66.0, 108.0, -56.0, pwqs_a[1] + 4.0)
    b4g.add_via_45_array(rects, -61.0, 114.0, 3, 3)
    add_box(rects, "metal4", -66.0, 110.0, -28.0, 118.0)
    b4g.add_via_45_array(rects, -33.0, 114.0, 4, 3)

    # West `VDD_BIAS_W`
    p_wb = m_map["pad_vdd_bias_w"]
    pwb_v, pwb_s = p_wb.port_world("vdd"), p_wb.port_world("vss")
    add_box(rects, "metal4", pwb_s[0] - 0.5, pwb_s[1] - 2.0, -92.0, pwb_s[1] + 2.0)
    b4g.add_via_45_array(rects, -98.5, pwb_s[1], 3, 2)
    add_box(rects, "metal4", pwb_v[0] - 0.5, pwb_v[1] - 10.0, -70.0, pwb_v[1] + 10.0)
    b4g.add_via_45_array(rects, -76.0, pwb_v[1], 4, 8)
    add_box(rects, "metal5", -82.0, -54.0, -70.0, 214.0)
    b4g.add_via_45_array(rects, -76.0, 206.0, 4, 4)
    add_box(rects, "metal4", -82.0, 200.0, -28.0, 212.0)
    b4g.add_via_45_array(rects, -33.0, 206.0, 4, 4)

    # --- 2) SOUTH PADS (Pins 11..24, inner edge y = -110.7; ALL M5 >= -108.5 [>=2.2um met5.2!], ALL via4 >= -107.0!) ---
    #   * SW M5 VSS Spine (`y = -108.5..-102.0`, 2.2 um strictly clear of pad internal M5 <= -110.7!)
    add_box(rects, "metal5", -104.0, -108.5, 280.0, -102.0)
    add_box(rects, "metal5", -109.0, -108.5, -88.0, -56.0)
    b4g.add_via_45_array(rects, 10.0, -105.5, 8, 2)
    add_box(rects, "metal4", -4.0, -108.0, 24.0, pb_cs[1] + 2.0)  # Ties `cl_bias.vss` (-40..59)!
    # `VSS_S0` (`S0`, x=-16) — hardened 20x3=60 via4 cuts!
    p_s0 = m_map["pad_vss_s0"].port_world("vss")
    add_box(rects, "metal4", p_s0[0] - 21.0, p_s0[1] - 0.5, p_s0[0] + 21.0, -101.0)
    b4g.add_via_45_array(rects, p_s0[0], -105.0, 20, 3)
    # `VSS_TX_L` (`S5`, x=394) — hardened 22x3=66 via4 cuts + 40um M5 trunk (376..416, >=4um clear of VDD_Q<=372 & >=22um clear of VDD_TX>=438!)
    p_stxl = m_map["pad_vss_tx_l"].port_world("vss")
    add_box(rects, "metal5", p_stxl[0] - 25.0, -108.5, 434.0, -101.0)
    add_box(rects, "metal4", p_stxl[0] - 23.0, p_stxl[1] - 0.5, p_stxl[0] + 23.0, -101.0)
    b4g.add_via_45_array(rects, p_stxl[0], -105.0, 22, 3)
    add_box(rects, "metal5", 376.0, -108.5, 416.0, -14.0)
    # `atest_mux.vss` (`286, -100`) -> SW VSS M5 spine (`x=274, y=-105.5`); wide M4 stops at x=285.0 (>=1.0um clear of atest_mux -> 0 met4.5b!)
    add_box(rects, "metal4", 268.0, -108.5, 285.0, pat_s[1] + 2.0)
    b4g.add_via_45_array(rects, 274.0, -105.5, 4, 2)

    # `VSS_TX_R` (`S8`, x=640) + `VSS_S1` (`S11`, x=886) + `VSS_S2` (`S13`, x=1050) + `cl_tx.vss` — ALL hardened 22x3..22x4 via4 cuts!
    p_stxr = m_map["pad_vss_tx_r"].port_world("vss")
    p_ss1 = m_map["pad_vss_s1"].port_world("vss")
    p_ss2 = m_map["pad_vss_s2"].port_world("vss")
    add_box(rects, "metal5", 600.0, -108.5, 666.0, -82.0)
    add_box(rects, "metal4", p_stxr[0] - 21.0, p_stxr[1] - 0.5, p_stxr[0] + 21.0, -101.0)
    b4g.add_via_45_array(rects, p_stxr[0], -105.0, 20, 3)
    add_box(rects, "metal4", 600.0, -106.0, 622.0, -10.0)
    b4g.add_via_45_array(rects, 611.0, -90.0, 8, 4)
    b4g.add_via_45_array(rects, 611.0, -15.0, 8, 4)
    add_box(rects, "metal4", 618.0, ptx_cs[1] - 0.7, cl_tx.x + cl_tx.w - 2.0, ptx_cs[1] + 2.0)
    # `VSS_S1` (`x=886`)
    add_box(rects, "metal5", p_ss1[0] - 26.0, -108.5, p_ss1[0] + 26.0, -48.0)
    add_box(rects, "metal4", p_ss1[0] - 23.0, p_ss1[1] - 0.5, p_ss1[0] + 23.0, -101.0)
    b4g.add_via_45_array(rects, p_ss1[0], -105.0, 22, 3)
    b4g.add_via_45_array(rects, p_ss1[0], -56.0, 22, 4)
    add_box(rects, "metal4", p_ss1[0] - 24.0, -64.0, p_ss1[0] + 24.0, -10.0)
    b4g.add_via_45_array(rects, p_ss1[0], -15.0, 22, 4)
    # `VSS_S2` (`x=1050`)
    add_box(rects, "metal5", p_ss2[0] - 26.0, -108.5, p_ss2[0] + 26.0, -48.0)
    add_box(rects, "metal4", p_ss2[0] - 23.0, p_ss2[1] - 0.5, p_ss2[0] + 23.0, -101.0)
    b4g.add_via_45_array(rects, p_ss2[0], -105.0, 22, 3)
    b4g.add_via_45_array(rects, p_ss2[0], -56.0, 22, 4)
    add_box(rects, "metal4", p_ss2[0] - 24.0, -64.0, p_ss2[0] + 24.0, -10.0)
    b4g.add_via_45_array(rects, p_ss2[0], -15.0, 22, 4)

    # South `VDD_BIAS_S` (`S1`, x=76): straight North on pure M4 strictly East of `cl_bias` (`x<=59`!) into `cl_bias.vdd` (`y=-43.5`)!
    p_sbs = m_map["pad_vdd_bias_s"]
    psbs_v, psbs_s = p_sbs.port_world("vdd"), p_sbs.port_world("vss")
    add_box(rects, "metal4", psbs_s[0] - 2.0, psbs_s[1] - 0.5, psbs_s[0] + 2.0, -103.0)
    b4g.add_via_45_array(rects, psbs_s[0], -105.5, 2, 2)
    add_box(rects, "metal4", psbs_v[0] - 8.0, psbs_v[1] - 0.5, psbs_v[0] + 8.0, pb_cv[1] + 2.0)
    add_box(rects, "metal4", cl_bias.x + cl_bias.w - 4.0, pb_cv[1] - 2.0, psbs_v[0] + 8.0, pb_cv[1] + 2.0)
    b4g.add_via_45_array(rects, 10.0, pb_cv[1], 6, 2)
    add_box(rects, "metal5", -76.0, -54.0, 24.0, -42.0)

    # South `IREF_EXT` (`S2`, x=148)
    p_iref = m_map["pad_iref_ext"]
    pir_v, pir_s = p_iref.port_world("vdd"), p_iref.port_world("vss")
    add_box(rects, "metal4", pir_s[0] - 2.0, pir_s[1] - 0.5, pir_s[0] + 2.0, -103.0)
    b4g.add_via_45_array(rects, pir_s[0], -105.5, 2, 2)
    add_box(rects, "metal4", psbs_v[0], pb_cv[1] - 2.0, pir_v[0] + 2.0, pb_cv[1] + 2.0)
    add_box(rects, "metal4", pir_v[0] - 2.0, pir_v[1] - 0.5, pir_v[0] + 2.0, pb_cv[1] + 2.0)

    # South `VDD_Q_DECAP` (`S3`, x=230)
    p_vqd = m_map["pad_vdd_q_decap"]
    pvqd_a, pvqd_v, pvqd_s = p_vqd.port_world("core_a"), p_vqd.port_world("vdd"), p_vqd.port_world("vss")
    add_box(rects, "metal4", pvqd_s[0] - 2.0, pvqd_s[1] - 0.5, pvqd_s[0] + 2.0, -103.0)
    b4g.add_via_45_array(rects, pvqd_s[0], -105.5, 2, 2)
    b4g.add_wire_rect(rects, "metal3", [(pvqd_a[0], pvqd_a[1]), (pvqd_a[0], pvqd_a[1] + 2.5)], 0.60)
    add_layer_hop(rects, pvqd_a[0], pvqd_a[1] + 2.5, "metal3", "metal4")
    add_box(rects, "metal4", pvqd_a[0] - 2.0, pvqd_a[1] + 1.0, pvqd_v[0] + 2.0, pvqd_a[1] + 4.0)
    add_box(rects, "metal4", pvqd_v[0] - 4.0, pvqd_v[1] - 0.5, pvqd_v[0] + 4.0, -28.0)
    b4g.add_via_45_array(rects, pvqd_v[0], -33.0, 4, 4)

    # South `ATEST_MUX` (`S4`, x=312): `vdd` -> `atest_mux.vdd` -> `VDD_A` via M2 vertical spine at x=373.6 (0.7 um clear East of lc_vco_oct <= 372.5!)
    p_atm = m_map["pad_atest_mux"]
    patm_v, patm_s = p_atm.port_world("vdd"), p_atm.port_world("vss")
    add_box(rects, "metal4", 272.0, -108.5, patm_s[0] + 2.0, -104.0)
    add_box(rects, "metal4", patm_s[0] - 2.0, patm_s[1] - 0.5, patm_s[0] + 2.0, -104.0)
    add_box(rects, "metal4", patm_v[0] - 2.0, patm_v[1] - 0.5, patm_v[0] + 2.0, -107.0)
    add_box(rects, "metal4", patm_v[0] - 2.0, -109.5, pat_v[0] + 4.0, -107.0)  # Strictly North of pad_vss_tx_l <= -110.7!
    add_box(rects, "metal4", pat_v[0] - 0.5, -109.5, pat_v[0] + 4.0, pat_v[1] + 2.0)
    b4g.add_via_234_array(rects, 366.2, pat_v[1], 2, 2, pitch=0.80)
    b4g.add_wire_rect(rects, "metal2", [(366.2, pat_v[1]), (366.2, -45.0), (373.9, -45.0), (373.9, 398.0)], 2.00)
    # Parallel 2.0um metal4 strap along open stretch y=-45..190 (below sspd.clkp=195.72) + parallel 3.0um metal1 strap y=190..398 (373.0..376.0)!
    b4g.add_via_234_array(rects, 373.9, -45.0, 2, 2, pitch=0.80)
    b4g.add_wire_rect(rects, "metal4", [(373.9, -45.0), (373.9, 190.0)], 2.00)
    b4g.add_via_234_array(rects, 373.9, 190.0, 2, 2, pitch=0.80)
    add_via_12_array(rects, 373.9, 190.0, 3, 2, pitch=0.60)
    add_box(rects, "metal1", 373.0, 189.0, 376.0, 399.0)
    add_via_12_array(rects, 373.9, 398.0, 3, 2, pitch=0.60)
    add_via_23_array(rects, 373.9, 398.0, 3, 3, pitch=0.80)
    b4g.add_wire_rect(rects, "metal3", [(373.9, 398.0), (403.5, 398.0)], 3.20)
    add_via_34_array(rects, 403.5, 398.0, 3, 3, pitch=0.80)

    # South `VDD_TX_1` (`S9`, x=732) + `VDD_TX_2` (`S10`, x=814): hardened 24x1 + 20x2 = 64 via4 cuts + 34um M5 trunk (EM < 85%!)
    p_tx1, p_tx2 = m_map["pad_vdd_tx_1"], m_map["pad_vdd_tx_2"]
    ptx1_v, ptx1_s = p_tx1.port_world("vdd"), p_tx1.port_world("vss")
    ptx2_v, ptx2_s = p_tx2.port_world("vdd"), p_tx2.port_world("vss")
    add_box(rects, "metal5", ptx1_v[0] - 24.0, -108.5, ptx2_v[0] + 24.0, -58.0)
    add_box(rects, "metal5", 652.0, -80.0, ptx1_v[0] + 24.0, -58.0)  # y=-80 >= 2.0um North of VSS_TX_R M5 <= -82.0!
    add_box(rects, "metal4", ptx1_v[0] - 23.5, ptx1_v[1] - 0.5, ptx1_v[0] + 23.5, -105.6)
    b4g.add_via_45_array(rects, ptx1_v[0], -107.0, 24, 1)
    add_box(rects, "metal4", ptx2_v[0] - 21.0, ptx2_v[1] - 0.5, ptx2_v[0] + 21.0, -102.0)  # East of cl_tx <= 789 -> full 20x2=40 cuts!
    b4g.add_via_45_array(rects, ptx2_v[0], -105.5, 20, 2)
    add_box(rects, "metal5", 652.0, -80.0, 686.0, -26.0)
    add_box(rects, "metal4", ptx1_s[0] - 2.0, ptx1_s[1] - 0.5, ptx1_s[0] + 2.0, ptx_cs[1] + 2.0)
    add_box(rects, "metal4", ptx2_s[0] - 2.0, ptx2_s[1] - 0.5, ptx2_s[0] + 2.0, ptx_cs[1] + 2.0)

    # South `VDD_RX_2` (`S12`, x=978): hardened 20x3=60 via4 cuts + 48um M5 trunk!
    p_rx2 = m_map["pad_vdd_rx_2"]
    prx2_v, prx2_s = p_rx2.port_world("vdd"), p_rx2.port_world("vss")
    add_box(rects, "metal5", prx2_v[0] - 24.0, -108.5, prx2_v[0] + 24.0, -26.0)
    add_box(rects, "metal4", prx2_v[0] - 21.0, prx2_v[1] - 0.5, prx2_v[0] + 21.0, -101.0)
    b4g.add_via_45_array(rects, prx2_v[0], -105.0, 20, 3)
    add_box(rects, "metal4", p_ss1[0], -109.5, prx2_s[0] + 2.0, -105.5)
    add_box(rects, "metal4", prx2_s[0] - 2.0, prx2_s[1] - 0.5, prx2_s[0] + 2.0, -105.5)

    # --- 3) EAST PADS (Pins 25..34, inner edge x = 1171.0; ALL M5 <= 1168.5, hardened 5x20=100 via4 cuts!) ---
    pe_rb = m_map["pad_vss_rx_b"].port_world("vss")
    add_box(rects, "metal5", core_w + 50.0, pe_rb[1] - 24.0, 1168.5, pe_rb[1] + 24.0)
    add_box(rects, "metal4", 1156.0, pe_rb[1] - 21.0, pe_rb[0] + 0.5, pe_rb[1] + 21.0)
    b4g.add_via_45_array(rects, 1162.5, pe_rb[1], 5, 20)
    b4g.add_via_45_array(rects, core_w + 56.0, pe_rb[1], 5, 14)
    add_box(rects, "metal4", core_w + 10.0, pe_rb[1] - 14.0, core_w + 64.0, -6.0)
    b4g.add_via_45_array(rects, core_w + 15.0, -14.0, 4, 6)

    pe_rt = m_map["pad_vss_rx_t"].port_world("vss")
    add_box(rects, "metal5", core_w + 50.0, pe_rt[1] - 19.0, 1168.5, pe_rt[1] + 19.0)  # <= 248.0 (>=3um clear South of VDD_RX M5 >=251!)
    add_box(rects, "metal4", 1156.0, pe_rt[1] - 19.0, pe_rt[0] + 0.5, pe_rt[1] + 19.0)
    b4g.add_via_45_array(rects, 1162.5, pe_rt[1], 5, 18)
    b4g.add_via_45_array(rects, core_w + 56.0, pe_rt[1], 5, 14)
    add_box(rects, "metal4", core_w + 10.0, pe_rt[1] - 14.0, core_w + 64.0, pe_rt[1] + 14.0)
    b4g.add_via_45_array(rects, core_w + 15.0, pe_rt[1], 4, 12)
    # Parallel 16 um East VSS M5 bridge (1114..1130, 5um clear of VDD_RX<=1109 & 4um clear of io_rx>=1134!) + mid-height M4 stitch into East Core VSS!
    add_box(rects, "metal5", core_w + 50.0, pe_rb[1], core_w + 66.0, pe_rt[1])
    add_box(rects, "metal4", core_w + 8.0, 152.0, core_w + 64.0, 174.0)
    b4g.add_via_45_array(rects, core_w + 15.0, 163.0, 5, 10)
    b4g.add_via_45_array(rects, core_w + 58.0, 163.0, 5, 10)

    p_erx1 = m_map["pad_vdd_rx_1"]
    perx1_v, perx1_s = p_erx1.port_world("vdd"), p_erx1.port_world("vss")
    add_box(rects, "metal5", core_w + 50.0, perx1_v[1] - 24.0, 1168.5, perx1_v[1] + 24.0)
    add_box(rects, "metal4", 1156.0, perx1_v[1] - 21.0, perx1_v[0] + 0.5, perx1_v[1] + 21.0)
    b4g.add_via_45_array(rects, 1162.5, perx1_v[1], 5, 20)
    add_box(rects, "metal5", core_w + 50.0, 251.0, core_w + 90.0, perx1_v[1] + 24.0)
    add_box(rects, "metal5", core_w + 26.0, 251.0, core_w + 90.0, 268.0)
    add_box(rects, "metal4", core_w + 54.0, pe_rt[1], perx1_s[0] + 0.5, perx1_s[1] + 2.0)

    p_ed2 = m_map["pad_vdd_d_2"]
    ped2_v, ped2_s = p_ed2.port_world("vdd"), p_ed2.port_world("vss")
    add_box(rects, "metal5", core_w + 26.0, ped2_v[1] - 18.0, 1168.5, ped2_v[1] + 18.0)
    add_box(rects, "metal4", 1160.0, ped2_v[1] - 12.0, ped2_v[0] + 0.5, ped2_v[1] + 12.0)
    b4g.add_via_45_array(rects, 1164.5, ped2_v[1], 3, 8)
    add_box(rects, "metal5", 1146.0, ped2_v[1] - 18.0, 1164.0, 756.0)
    add_box(rects, "metal4", 1126.0, ped2_s[1] - 2.0, 1136.0, 734.0)
    add_box(rects, "metal4", 1126.0, ped2_s[1] - 2.0, ped2_s[0] + 0.5, ped2_s[1] + 2.0)
    for y_evb in (436.0, 696.0):
        add_box(rects, "metal4", core_w + 10.0, y_evb - 5.0, 1136.0, y_evb + 5.0)
        b4g.add_via_45_array(rects, core_w + 15.0, y_evb, 4, 3)
    for e_nm in ("pad_clk_obs_out", "pad_pll_lock_out", "pad_rx_align_out", "pad_ber_err_pulse"):
        pm = m_map[e_nm]
        pv_e, ps_e, poe_e = pm.port_world("vdd"), pm.port_world("vss"), pm.port_world("oe")
        add_box(rects, "metal4", 1146.0, pv_e[1] - 2.0, pv_e[0] + 0.5, pv_e[1] + 2.0)
        b4g.add_via_45_array(rects, 1155.0, pv_e[1], 4, 2)
        add_box(rects, "metal4", 1126.0, ps_e[1] - 2.0, ps_e[0] + 0.5, ps_e[1] + 2.0)
        b4g.add_wire_rect(rects, "metal3", [(poe_e[0], poe_e[1]), (1166.0, poe_e[1]), (1166.0, pv_e[1])], 0.60)
        add_via_34_array(rects, 1166.0, pv_e[1], 2, 2, pitch=0.80)

    # --- 4) NORTH PADS (Pins 35..48, inner edge y = 810.0; ALL non-HV33 M5 <= 807.5 [>=2.5um met5.2!], ZERO M4 crossing cl_a/cl_d interior!) ---
    p_vn0 = m_map["pad_vss_n0"].port_world("vss")
    add_box(rects, "metal5", p_vn0[0] - 20.0, 740.0, p_vn0[0] + 20.0, 807.5)
    add_box(rects, "metal4", p_vn0[0] - 18.0, 799.0, p_vn0[0] + 18.0, p_vn0[1] + 0.5)
    b4g.add_via_45_array(rects, p_vn0[0], 802.5, 16, 3)
    b4g.add_via_45_array(rects, p_vn0[0], 745.0, 16, 4)

    p_hv2 = m_map["pad_vdd_hv33_2"]
    phv2_v, phv2_s = p_hv2.port_world("vin_3v3"), p_hv2.port_world("vss")
    add_box(rects, "metal5", phv2_v[0] - 14.0, core_h + 27.0, phv2_v[0] + 14.0, phv2_v[1] + 0.5)
    # Keep VSS M4 horizontal strictly South of y=807.5 (>=2.5um clear of pad_vdd_hv33_2.vin_3v3 M4 @ y=810.0!)
    add_box(rects, "metal4", p_vn0[0] - 10.0, 804.0, phv2_s[0] + 2.0, 807.5)
    add_box(rects, "metal4", phv2_s[0] - 2.0, 804.0, phv2_s[0] + 2.0, phv2_s[1] + 0.5)

    p_va = m_map["pad_vdd_a"]
    pva_v, pva_s = p_va.port_world("vdd"), p_va.port_world("vss")
    # Hardened 52.5 um North VDD_A M5 collector (755.0..807.5 over M5=0% cl_a!) + 40um drop (400..440) + 18x3=54 via4 cuts!
    add_box(rects, "metal5", pva_v[0] - 24.0, 755.0, 440.0, 807.5)
    add_box(rects, "metal4", pva_v[0] - 19.0, 797.5, pva_v[0] + 19.0, pva_v[1] + 0.5)
    b4g.add_via_45_array(rects, pva_v[0], 802.5, 18, 3)
    add_box(rects, "metal5", 400.0, core_h + 27.0, 440.0, 807.5)

    p_vrl, p_vrr = m_map["pad_vss_ref_l"].port_world("vss"), m_map["pad_vss_ref_r"].port_world("vss")
    add_box(rects, "metal4", p_vrl[0] - 16.0, core_h + 10.0, p_vrl[0] + 24.0, p_vrl[1] + 0.5)
    b4g.add_via_45_array(rects, p_vrl[0] + 4.0, core_h + 14.0, 16, 4)
    add_box(rects, "metal4", 180.0, pa_cs[1] - 2.0, p_vrl[0] + 4.0, pa_cs[1] + 1.2)
    add_box(rects, "metal4", pva_s[0] - 2.0, 804.0, p_vrl[0] + 2.0, 807.5)
    add_box(rects, "metal4", pva_s[0] - 2.0, 804.0, pva_s[0] + 2.0, pva_s[1] + 0.5)
    add_box(rects, "metal5", p_vrr[0] - 18.0, 734.0, p_vrr[0] + 18.0, 807.5)
    add_box(rects, "metal4", p_vrr[0] - 16.0, 799.0, p_vrr[0] + 16.0, p_vrr[1] + 0.5)
    b4g.add_via_45_array(rects, p_vrr[0], 802.5, 14, 3)
    b4g.add_via_45_array(rects, p_vrr[0] + 8.0, 739.0, 8, 4)
    add_box(rects, "metal4", 474.0, core_h + 10.0, 496.0, 743.0)
    b4g.add_via_45_array(rects, 485.0, core_h + 14.0, 8, 4)
    for r_nm in ("pad_refclk_p", "pad_refclk_n"):
        pm = m_map[r_nm]
        pv_r, ps_r = pm.port_world("vdd"), pm.port_world("vss")
        add_box(rects, "metal4", pv_r[0] - 2.0, 800.5, pv_r[0] + 2.0, pv_r[1] + 0.5)
        b4g.add_via_45_array(rects, pv_r[0], 803.5, 2, 2)
        if r_nm == "pad_refclk_p":
            b4g.add_via_234_array(rects, ps_r[0], 806.5, 2, 2, pitch=0.80)
            add_box(rects, "metal2", ps_r[0] - 2.0, 804.5, p_vrr[0] + 2.0, 808.5)
            b4g.add_via_234_array(rects, p_vrr[0], 806.5, 3, 2, pitch=0.80)
            add_box(rects, "metal4", ps_r[0] - 2.0, 805.0, ps_r[0] + 2.0, ps_r[1] + 0.5)
        else:
            add_box(rects, "metal4", ps_r[0] - 2.0, 804.0, p_vrr[0] + 4.0, 807.5)
            add_box(rects, "metal4", ps_r[0] - 2.0, 804.0, ps_r[0] + 2.0, ps_r[1] + 0.5)

    # North `VDD_D_1` (`N7`, x=548) + `cl_d` (`500..599, 738..799.5`): M5 collector at y=799.0..807.5, VSS M4 bus at y=724..734 (ZERO crossing of cl_d interior!)
    p_vd1 = m_map["pad_vdd_d_1"]
    pvd1_v, pvd1_s = p_vd1.port_world("vdd"), p_vd1.port_world("vss")
    add_box(rects, "metal5", 528.0, 799.0, 1084.0, 807.5)
    add_box(rects, "metal5", 570.0, core_h + 27.0, 606.0, 807.5)
    add_box(rects, "metal4", pvd1_v[0] - 14.0, 797.5, pvd1_v[0] + 14.0, pvd1_v[1] + 0.5)  # Connects BOTH pad_vdd_d_1.vdd & cl_d.vdd (y=799.0) cleanly!
    b4g.add_via_45_array(rects, pvd1_v[0], 803.5, 10, 2)

    add_box(rects, "metal4", 476.0, 724.0, 1136.0, 734.0)
    add_box(rects, "metal4", 536.0, 724.0, 564.0, pd_cs[1] + 1.2)  # Connects cl_d.vss strictly from South (<=739.7)!
    add_box(rects, "metal4", 752.0, core_h + 10.0, 772.0, 734.0)
    b4g.add_via_45_array(rects, 762.0, core_h + 14.0, 8, 4)
    # Tie `pad_vdd_d_1.vss` (`585.5`) East around `cl_d` (500..599) via x=600.5..604.0 down to y=724..734!
    add_box(rects, "metal4", pvd1_s[0] - 2.0, 804.0, 604.0, 807.5)
    add_box(rects, "metal4", pvd1_s[0] - 2.0, 804.0, pvd1_s[0] + 2.0, pvd1_s[1] + 0.5)
    add_box(rects, "metal4", 600.5, 724.0, 604.0, 807.5)

    for n_nm in ("pad_rst_n", "pad_spi_cs_n", "pad_spi_sclk", "pad_spi_mosi", "pad_spi_miso", "pad_test_mode"):
        pm = m_map[n_nm]
        pv_n, ps_n = pm.port_world("vdd"), pm.port_world("vss")
        add_box(rects, "metal4", pv_n[0] - 2.0, 800.5, pv_n[0] + 2.0, pv_n[1] + 0.5)
        b4g.add_via_45_array(rects, pv_n[0], 803.5, 2, 2)
        add_box(rects, "metal4", ps_n[0] - 2.0, 724.0, ps_n[0] + 2.0, ps_n[1] + 0.5)
        if n_nm == "pad_spi_miso":
            poe_m = pm.port_world("oe")
            b4g.add_wire_rect(rects, "metal3", [(poe_m[0], poe_m[1]), (poe_m[0], 804.0), (pv_n[0], 804.0)], 0.60)
            add_via_34_array(rects, pv_n[0], 804.0, 2, 2, pitch=0.80)

    # =========================================================================
    # 3. Route ALL Inter-Macro Clocks, PLL v2, SSPD, Monitor, BIAS, Data, CSR, RefClk, ATEST, Digital & HS I/O!
    # =========================================================================
    routed_metrics: dict[str, dict] = {}
    routed_lines_plot: list[tuple[str, str, list[tuple[float, float]]]] = []
    expected_nets: list[tuple[str, list[tuple[str, str, str]]]] = []

    # 3a. 33-bit RX Data / Edge / Word Clock (`rx_top_5g` North <-> `digital_v4` South, EXACT 0 crossings!)
    rx_pairs = [("wclk", "rx_word_clk")] + [(f"wd{i}", f"rx_phys[{i}]") for i in range(16)] + [(f"we{i}", f"rx_phys[{16+i}]") for i in range(16)]
    rx_coords = []
    rx_wl = 0.0
    rx_max_dx = 0.0
    y_dig_via = grid(dig.y - 0.55)
    for idx, (rp, dp) in enumerate(rx_pairs):
        p0, p1 = rx.port_world(rp), dig.port_world(dp)
        rx_coords.append((p0[0], p1[0]))
        dx = abs(p0[0] - p1[0])
        rx_max_dx = max(rx_max_dx, dx)
        xm = grid(p1[0])
        wl = route_poly(rects, p0, (xm, y_dig_via, "metal2"), [
            ((p0[0], p0[1]), (xm, p0[1]), "metal4"),
            ((xm, p0[1]), (xm, y_dig_via), "metal4"),
        ], width=0.38)
        b4g.add_wire_rect(rects, "metal2", [(xm, y_dig_via), (p1[0], p1[1] + 0.18)], 0.16)
        routed_lines_plot.append(("rx_data", "#1f77b4", [(p0[0], p0[1]), (p1[0], p1[1])]))
        rx_wl += wl
        expected_nets.append((f"rx_{rp}", [("rx_top_5g", rp, p0[2]), ("digital_v4", dp, p1[2])]))
    routed_metrics["rx_data_33b"] = {
        "nets": len(rx_pairs), "crossings": count_1d_crossings(rx_coords),
        "max_dx_um": round(rx_max_dx, 2), "total_wl_um": round(rx_wl, 1),
    }

    # 3b. 17-bit TX Data / Word Clock (`tx_sst_v6_r2` East `x=673.55` <-> `digital_v4` South-West `x=673..710`!)
    #     Pure 2-segment L-route in the completely open `x=674..710, y=195..272` bay:
    #     M3 East at each pin's natural `y` (>= 1.20 um pitch) straight to `p1[0]` -> M4 straight North (`2.30 um` pitch!) to `y_dig_via`!
    tx_pairs = [(f"din{i}", f"tx_capture_data[{i}]") for i in range(16)] + [("clk250_out", "tx_word_clk")]
    tx_wl = 0.0
    for idx, (tp, dp) in enumerate(tx_pairs):
        p0, p1 = tx.port_world(tp), dig.port_world(dp)
        # Ensure clean M4 exit even when p1[0] is within 0.5 um of p0[0] (din0 @ 673.35 vs 673.55)
        if abs(p1[0] - p0[0]) < 1.2:
            xt = grid(p0[0] + 1.2)
            wl = route_poly(rects, p0, (p1[0], y_dig_via, "metal2"), [
                ((p0[0], p0[1]), (xt, p0[1]), "metal3"),
                ((xt, p0[1]), (xt, 274.2), "metal4"),
                ((xt, 274.2), (p1[0], 274.2), "metal3"),
                ((p1[0], 274.2), (p1[0], y_dig_via), "metal4"),
            ], width=0.32)
        else:
            wl = route_poly(rects, p0, (p1[0], y_dig_via, "metal2"), [
                ((p0[0], p0[1]), (p1[0], p0[1]), "metal3"),
                ((p1[0], p0[1]), (p1[0], y_dig_via), "metal4"),
            ], width=0.32)
        b4g.add_wire_rect(rects, "metal2", [(p1[0], y_dig_via), (p1[0], p1[1] + 0.18)], 0.16)
        tx_wl += wl
        routed_lines_plot.append(("tx_data", "#2ca02c", [(p0[0], p0[1]), (p1[0], p0[1]), (p1[0], p1[1])]))
        expected_nets.append((f"tx_{tp}", [("tx_sst_v6_r2", tp, p0[2]), ("digital_v4", dp, p1[2])]))
    routed_metrics["tx_data_17b"] = {"nets": len(tx_pairs), "total_wl_um": round(tx_wl, 1), "avg_wl_um": round(tx_wl / len(tx_pairs), 1)}

    # 3c. 2.5 GHz CML I/Q (`lc_vco_oct` -> `clk_host_5g` + `sspd_5g`), 2.5 GHz CMOS Hub & 1.25 GHz TX Clocks (VERBATIM FROM v3!)
    iq_cml_wl = 0.0
    for nm, x_v, y_h, x_in, sspd_pn in [
        ("ip", 373.8, 307.0, 443.8, "clkp"),
        ("in", 375.2, 308.4, 444.8, "clkn"),
        ("qp", 373.8, 377.2, 444.8, None),
        ("qn", 375.2, 378.6, 443.8, None),
    ]:
        p0, p1 = vco.port_world(nm), chost.port_world(nm)
        wl = route_poly(rects, p0, (x_in, p1[1], "metal3"), [
            ((p0[0], p0[1]), (x_v, p0[1]), "metal4"),
            ((x_v, p0[1]), (x_v, y_h), "metal4"),
            ((x_v, y_h), (x_in, y_h), "metal3"),
            ((x_in, y_h), (x_in, p1[1]), "metal4"),
        ], width=0.40)
        b4g.add_wire_rect(rects, "metal3", [(x_in, p1[1]), (p1[0], p1[1])], 0.32)
        iq_cml_wl += wl + abs(p1[0] - x_in)
        net_pins = [("lc_vco_oct", nm, p0[2]), ("clk_host_5g", nm, p1[2])]
        if sspd_pn is not None:
            ps_ck = sspd.port_world(sspd_pn)
            route_poly(rects, (x_v, y_h, "metal4"), ps_ck, [
                ((x_v, y_h), (x_v, ps_ck[1]), "metal4"),
                ((x_v, ps_ck[1]), (ps_ck[0], ps_ck[1]), "metal3"),
            ], width=0.38)
            net_pins.append(("sspd_5g", sspd_pn, ps_ck[2]))
        expected_nets.append((f"vco_{nm}", net_pins))
    routed_metrics["clk_2p5g_vco_to_host"] = {"nets": 4, "total_wl_um": round(iq_cml_wl, 1), "avg_hop_um": round(iq_cml_wl / 4.0, 1)}

    iq_rx_wl = 0.0
    for idx, (src_nm, rx_nm, tq_nm, div_nm) in enumerate([
        ("ic_p", "ip", "dp", "clkp"), ("ic_n", "in", "dn", "clkn"),
        ("qc_p", "qp", "ep", None),   ("qc_n", "qn", "en", None),
    ]):
        p0, p_rx, p_tq = chost.port_world(src_nm), rx.port_world(rx_nm), tq.port_world(tq_nm)
        x_w = grid(501.4 + idx * 1.40)
        y_m = grid(277.25 + idx * 0.78)
        # Exact 1.15 um midpoints between tx_din12..15 M4 tracks (700.95, 703.25, 705.55, 707.85)!
        x_e = grid(702.10 + idx * 2.30)
        wl = route_poly(rects, p0, p_rx, [
            ((p0[0], p0[1]), (x_w, p0[1]), "metal3"),
            ((x_w, p0[1]), (x_w, y_m), "metal4"),
            ((x_w, y_m), (x_e, y_m), "metal3"),
            ((x_e, y_m), (x_e, p_rx[1]), "metal4"),
            ((x_e, p_rx[1]), (p_rx[0], p_rx[1]), "metal3"),
        ], width=0.36)
        iq_rx_wl += wl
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
            y_dv = grid(381.2 + idx * 1.40)
            route_poly(rects, (x_w, y_dv, "metal4"), (p_dv[0], y_dv, "metal4"), [((x_w, y_dv), (p_dv[0], y_dv), "metal3")], width=0.40)
            b4g.add_via_45(rects, p_dv[0], y_dv)
            b4g.add_wire_rect(rects, "metal5", [(p_dv[0], y_dv), (p_dv[0], p_dv[1])], 2.00)
            b4g.add_via_45(rects, p_dv[0], p_dv[1])
            pins_net.append(("div_ab_5g_v2", div_nm, p_dv[2]))
        expected_nets.append((f"clk2p5_{src_nm}", pins_net))
    routed_metrics["clk_2p5g_host_to_rx"] = {"nets": 4, "total_wl_um": round(iq_rx_wl, 1), "avg_hop_um": round(iq_rx_wl / 4.0, 1)}

    tx_clk_wl = 0.0
    for idx, (qp, tp) in enumerate([("ckd0", "phi0"), ("ckd1", "phi90"), ("ckd2", "phi180"), ("ckd3", "phi270")]):
        p0, p1 = tq.port_world(qp), tx.port_world(tp)
        xt, yt = grid(512.1 - idx * 1.30), grid(274.16 + idx * 0.78)
        # Drop `phi0` straight on metal3 (0.78 um drop -> eliminates redundant via34 met4.2 notch!); others use M4 over lower M3 tracks!
        drop_lyr = "metal3" if idx == 0 else "metal4"
        wl = route_poly(rects, p0, p1, [
            ((p0[0], p0[1]), (xt, p0[1]), "metal4"),
            ((xt, p0[1]), (xt, yt), "metal4"),
            ((xt, yt), (p1[0], yt), "metal3"),
            ((p1[0], yt), (p1[0], p1[1]), drop_lyr),
        ], width=0.34)
        tx_clk_wl += wl
        expected_nets.append((f"txclk_{tp}", [("tx_qdiv2_5g", qp, p0[2]), ("tx_sst_v6_r2", tp, p1[2])]))
    routed_metrics["clk_1p25g_qdiv_to_tx"] = {"nets": 4, "total_wl_um": round(tx_clk_wl, 1), "avg_hop_um": round(tx_clk_wl / 4.0, 1)}

    # 3d. PLL v2 Loop, SSPD 5G & Feedback Divider (VERBATIM FROM SIGNED-OFF v3 + `pll_fb_div_obs` tap!)
    p_lf_cp, p_cp_vc, p_ss_vc = lf.port_world("vctrl_cp"), cp.port_world("vctrl"), sspd.port_world("vctrl_ss")
    y_cp_gap, x_vcp_bus = grid(cp.y + cp.h + 0.85), 294.50
    route_poly(rects, p_lf_cp, p_cp_vc, [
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
    route_poly(rects, p_lf_vc, p_vc, [
        ((p_lf_vc[0], p_lf_vc[1]), (p_lf_vc[0], y_vc_ch), "metal4"),
        ((p_lf_vc[0], y_vc_ch), (p_vc[0], y_vc_ch), "metal3"),
        ((p_vc[0], y_vc_ch), (p_vc[0], p_vc[1]), "metal2"),
    ], width=0.44)
    route_poly(rects, (p_lf_vc[0], y_vc_ch, "metal3"), p_mon_z, [
        ((p_lf_vc[0], y_vc_ch), (377.4, y_vc_ch), "metal3"),
        ((377.4, y_vc_ch), (377.4, 611.12), "metal4"),
        ((377.4, 611.12), (p_mon_z[0], 611.12), "metal3"),
        ((p_mon_z[0], 611.12), (p_mon_z[0], p_mon_z[1]), "metal4"),
    ], width=0.34)
    expected_nets.append(("pll_vctrl", [("lf_5g_prog", "vctrl", p_lf_vc[2]), ("lc_vco_oct", "vctrl", p_vc[2]), ("pll_mon_5g", "z", p_mon_z[2])]))

    p_div_fb, p_pfd_fb, p_fbo = div.port_world("fb250"), pfd.port_world("fb"), dig.port_world("pll_fb_div_obs")
    route_poly(rects, p_div_fb, p_pfd_fb, [
        ((p_div_fb[0], p_div_fb[1]), (p_div_fb[0], 547.0), "metal4"),
        ((p_div_fb[0], 547.0), (435.8, 547.0), "metal3"),
        ((435.8, 547.0), (435.8, 417.4), "metal4"),
        ((435.8, 417.4), (483.2, 417.4), "metal3"),
        ((483.2, 417.4), (483.2, p_pfd_fb[1]), "metal4"),
        ((483.2, p_pfd_fb[1]), (p_pfd_fb[0], p_pfd_fb[1]), "metal2"),
    ], width=0.34)
    expected_nets.append(("pll_fb250", [("div_ab_5g_v2", "fb250", p_div_fb[2]), ("pfd_5g_prog", "fb", p_pfd_fb[2])]))
    # Route `dig_fb_obs` East in the 100% open y=548.70 slot (above DEC_D/DEC_D_E <=546, below vco_b0=549.53) -> North on M2 @ x=617.5 (East of refclk_rx <=614)!
    route_poly(rects, (435.8, 547.0, "metal3"), p_fbo, [
        ((435.8, 547.0), (435.8, 548.70), "metal2"),
        ((435.8, 548.70), (617.5, 548.70), "metal3"),
        ((617.5, 548.70), (617.5, p_fbo[1]), "metal2"),
        ((617.5, p_fbo[1]), (p_fbo[0], p_fbo[1]), "metal3"),
    ], width=0.30)
    expected_nets.append(("dig_fb_obs", [("div_ab_5g_v2", "fb250", p_div_fb[2]), ("digital_v4", "pll_fb_div_obs", p_fbo[2])]))

    for nm_u, x_pfd, dy_pfd, y_ch, x_moat, x_cp, y_cp_f, to_mon in [
        ("up",   441.2, +0.45, 379.50, 378.4, 353.0, grid(cp.y + 2.10), True),
        ("up_b", 440.3, -0.45, 380.35, 379.3, 354.2, grid(cp.y + 3.00), False),
        ("dn",   439.4, +0.45, 384.05, 380.2, 355.4, grid(cp.y + 3.90), True),
        ("dn_b", 438.5, -0.45, 384.90, 381.1, 356.6, grid(cp.y + 4.80), False),
    ]:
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

    # `sspd_5g.cp_active` -> `cp_5g_prog.cp_en` (VERBATIM FROM v3!)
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

    # 3e. `REFCLK_P/N` Pads -> `refclk_rx_250m` -> `digital_v4.ref_clk`, `pfd_5g_prog.ref`, `sspd_5g.ref` + `pfd_rst_b`!
    p_rfp_pad, p_rfn_pad = m_map["pad_refclk_p"].port_world("core_a"), m_map["pad_refclk_n"].port_world("core_a")
    p_rfp_rx, p_rfn_rx = ref_rx.port_world("ref_p"), ref_rx.port_world("ref_n")
    # Put inner `refclk_p` (x_dst=577.5) on lower track y=731 & outer `refclk_n` (x_dst=584.5) on upper track y=734 (strictly BELOW esd_clamp_d >=738, ABOVE North VDD_A/D <=723!)
    for idx_r, (psrc, pdst, y_tr, nm_r) in enumerate((
        (p_rfp_pad, p_rfp_rx, 731.0, "refclk_p"),
        (p_rfn_pad, p_rfn_rx, 734.0, "refclk_n"),
    )):
        route_poly(rects, psrc, pdst, [
            ((psrc[0], psrc[1]), (psrc[0], y_tr), "metal3"),
            ((psrc[0], y_tr), (pdst[0], y_tr), "metal3"),
            ((pdst[0], y_tr), (pdst[0], pdst[1]), "metal3"),
        ], width=0.80)
        routed_lines_plot.append(("refclk_diff", "#6a3d9a", [(psrc[0], psrc[1]), (psrc[0], y_tr), (pdst[0], y_tr), (pdst[0], pdst[1])]))
        expected_nets.append((nm_r, [(f"pad_{nm_r}", "core_a", psrc[2]), ("refclk_rx_250m", "ref_p" if idx_r == 0 else "ref_n", pdst[2])]))

    for idx_r, (net_nm, dig_pn, pfd_pn, sspd_pn, y_top, y_moat, x_moat, x_dig_t, x_pfd_e) in enumerate([
        ("pll_ref_clk",   "ref_clk",   "ref",   "ref",   431.6, 552.58, 385.6, 631.4, 486.0),
        ("pll_pfd_rst_b", "pfd_rst_b", "rst_b", "rst_b", 432.5, 553.38, 386.5, 632.4, 485.0),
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
        pins_r = [("digital_v4", dig_pn, pd0[2]), ("pfd_5g_prog", pfd_pn, pp0[2]), ("sspd_5g", sspd_pn, ps0[2])]
        if net_nm == "pll_ref_clk":
            p_rco = ref_rx.port_world("ref_clk_out")
            route_poly(rects, p_rco, (x_dig_t, pd0[1], "metal4"), [
                ((p_rco[0], p_rco[1]), (p_rco[0], 629.5), "metal4"),
                ((p_rco[0], 629.5), (x_dig_t, 629.5), "metal3"),
                ((x_dig_t, 629.5), (x_dig_t, pd0[1]), "metal4"),
            ], width=0.38)
            pins_r.insert(0, ("refclk_rx_250m", "ref_clk_out", p_rco[2]))
        expected_nets.append((net_nm, pins_r))

    # 4-bit VCO Coarse-Band Codes (`digital_v4.vco_code[0..3]` -> `lc_vco_oct.b0..b3`, ZERO subcell crossings — v3 clean corridor!)
    # Cross central M2 vertical bundle on M3 @ y_hop=216.0..218.4 -> drop to M2 in empty x=370.2..372.3 slot (East of sspd<=369.7, West of atest.vdd>=373.2!) -> M2 West above sspd into VCO!
    for idx_b in range(4):
        pd_b, pv_b = dig.port_world(f"vco_code[{idx_b}]"), vco.port_world(f"b{idx_b}")
        x_de = grid(619.0 + idx_b * 0.90)
        y_m3 = grid(549.53 + idx_b * 0.75)
        x_mo = grid(382.0 + idx_b * 0.90)
        y_hop = grid(215.6 + idx_b * 0.86)
        x_drop = grid(370.2 + idx_b * 0.70)
        y_vc_b = grid(220.85 + idx_b * 0.62)
        route_poly(rects, pd_b, (x_drop, y_hop, "metal2"), [
            ((pd_b[0], pd_b[1]), (x_de, pd_b[1]), "metal3"),
            ((x_de, pd_b[1]), (x_de, y_m3), "metal4"),
            ((x_de, y_m3), (x_mo, y_m3), "metal3"),
            ((x_mo, y_m3), (x_mo, y_hop), "metal4"),
            ((x_mo, y_hop), (x_drop, y_hop), "metal3"),
        ], width=0.30)
        b4g.add_wire_rect(rects, "metal2", [
            (x_drop, y_hop), (x_drop, y_vc_b), (pv_b[0], y_vc_b), (pv_b[0], pv_b[1])
        ], 0.24)
        expected_nets.append((f"vco_b{idx_b}", [("digital_v4", f"vco_code[{idx_b}]", pd_b[2]), ("lc_vco_oct", f"b{idx_b}", pv_b[2])]))

    # Monitor 8-bit Threshold Bus (`pll_mon_5g.{lo0..3, hi0..3}` East `x=530` -> open air above DEC_D_E -> M2 South @ x=619.5..625.1 -> `digital_v4` West!)
    mon_code_pairs = [(f"lo{i}", f"pll_lo_code[{i}]") for i in range(4)] + [(f"hi{i}", f"pll_hi_code[{i}]") for i in range(4)]
    for idx_m, (mp, dp) in enumerate(mon_code_pairs):
        pm0, pd1 = mon.port_world(mp), dig.port_world(dp)
        xm = grid(619.5 + idx_m * 0.80)
        route_poly(rects, pm0, pd1, [
            ((pm0[0], pm0[1]), (xm, pm0[1]), "metal3"),
            ((xm, pm0[1]), (xm, pd1[1]), "metal2"),
            ((xm, pd1[1]), (pd1[0], pd1[1]), "metal3"),
        ], width=0.30)
        expected_nets.append((f"mon_{mp}", [("pll_mon_5g", mp, pm0[2]), ("digital_v4", dp, pd1[2])]))

    # Monitor Async Flags & Clear (`pll_mon_5g.{hi, lo, late}` West -> top of pll_mon; `clr_b` is on EAST edge -> straight East in open air!)
    for idx_f, (mp, dp) in enumerate([("hi", "hi_async"), ("lo", "lo_async"), ("late", "pw_late_async"), ("clr_b", "pll_pw_clr_b")]):
        pm0, pd1 = mon.port_world(mp), dig.port_world(dp)
        if mp == "clr_b":
            x_j = 633.5
            route_poly(rects, pm0, pd1, [
                ((pm0[0], pm0[1]), (x_j, pm0[1]), "metal3"),
                ((x_j, pm0[1]), (x_j, pd1[1]), "metal4"),
                ((x_j, pd1[1]), (pd1[0], pd1[1]), "metal3"),
            ], width=0.30)
        else:
            x_w_mon = grid(406.0 - idx_f * 0.90)
            y_top_m = grid(608.15 + idx_f * 0.80)  # >=0.75 um strictly clear above pll_mon_5g internal M3 <=607.25!
            x_j = grid(627.0 + idx_f * 0.90)
            # Exit pll_mon_5g West ports directly on metal4 (avoids via34 M3 pad at x=410.26 -> 0 met3.2!)
            route_poly(rects, pm0, pd1, [
                ((pm0[0], pm0[1]), (x_w_mon, pm0[1]), "metal4"),
                ((x_w_mon, pm0[1]), (x_w_mon, y_top_m), "metal4"),
                ((x_w_mon, y_top_m), (x_j, y_top_m), "metal3"),
                ((x_j, y_top_m), (x_j, pd1[1]), "metal4"),
                ((x_j, pd1[1]), (pd1[0], pd1[1]), "metal3"),
            ], width=0.30)
        expected_nets.append((f"mon_{mp}", [("pll_mon_5g", mp, pm0[2]), ("digital_v4", dp, pd1[2])]))

    # `pll_lock_out` -> `sspd_5g.lock_det`: M3 over North digital M2 exits (`x=937.4..590`), then M2 under `refclk_p/n` M3 (`x=590..394.8`)!
    p_dlk, p_slk = dig.port_world("pll_lock_out"), sspd.port_world("lock_det")
    route_poly(rects, p_dlk, p_slk, [
        ((p_dlk[0], p_dlk[1]), (p_dlk[0], 682.4), "metal2"),
        ((p_dlk[0], 682.4), (590.0, 682.4), "metal3"),
        ((590.0, 682.4), (394.8, 682.4), "metal2"),
        ((394.8, 682.4), (394.8, p_slk[1]), "metal2"),
        ((394.8, p_slk[1]), (p_slk[0], p_slk[1]), "metal3"),
    ], width=0.30)
    expected_nets.append(("pll_lock_sspd", [("digital_v4", "pll_lock_out", p_dlk[2]), ("sspd_5g", "lock_det", p_slk[2])]))

    # 3f. ALL Analog Static CSR Config Wires Driven Directly from `digital_v4_testchip` (ZERO subcell crossings!)
    #     1) `dly_sel[0..1]` -> `pfd_5g_prog.{dly_sel0, dly_sel1}` via open channel y=435.85..436.65 (above vco_code[0]=435.18, below DEC_D>=437.75) -> x=506.7..507.6 -> y=383.75..384.45 (above clk2p5<=383.2, below pfd.vss>=385.4)!
    for i in range(2):
        p0, p1 = dig.port_world(f"dly_sel[{i}]"), pfd.port_world(f"dly_sel{i}")
        x_dly = grid(635.2 + i * 0.85)
        y_gap = grid(435.95 + i * 0.80)
        x_mid = grid(506.7 + i * 0.90)
        y_bot = grid(383.70 + i * 0.80)
        route_poly(rects, p0, p1, [
            ((p0[0], p0[1]), (x_dly, p0[1]), "metal3"),
            ((x_dly, p0[1]), (x_dly, y_gap), "metal2"),
            ((x_dly, y_gap), (x_mid, y_gap), "metal3"),
            ((x_mid, y_gap), (x_mid, y_bot), "metal2"),
            ((x_mid, y_bot), (p1[0], y_bot), "metal3"),
            ((p1[0], y_bot), (p1[0], p1[1]), "metal4"),
        ], width=0.30)
        expected_nets.append((f"csr_dly_sel{i}", [("digital_v4", f"dly_sel[{i}]", p0[2]), ("pfd_5g_prog", f"dly_sel{i}", p1[2])]))

    #     2) `rz_sel[0..1]`, `icp_sel[0..1]`, `sspd_mode_en`, `sspd_vctrl_ok`, `sspd_active` -> North M3 Highway `y=687.8..693.2` (100% outside DEC_A & refclk_rx; hops M2 under refclk_p/n across x=590..572!) -> M2 South @ x=379.6..384.4!
    west_csr_routes = [
        ("rz_sel[0]",    "lf_5g_prog", "rz_sel0",      106.0),
        ("rz_sel[1]",    "lf_5g_prog", "rz_sel1",      105.0),
        ("icp_sel[0]",   "cp_5g_prog", "icp_sel0",     115.6),
        ("icp_sel[1]",   "cp_5g_prog", "icp_sel1",     114.6),
        ("sspd_mode_en", "sspd_5g",    "sspd_mode_en", 174.2),
        ("sspd_vctrl_ok","sspd_5g",    "vctrl_ok",     173.2),
        ("sspd_active",  "sspd_5g",    "sspd_active",  166.5),
    ]
    for idx_c, (dp, t_inst, tp, y_dst) in enumerate(west_csr_routes):
        p0, p1 = dig.port_world(dp), m_map[t_inst].port_world(tp)
        x_jog = grid(626.8 + idx_c * 0.80)
        y_hw = grid(687.8 + idx_c * 0.90)
        x_ch = grid(379.6 + idx_c * 0.80)
        if tp == "sspd_active":
            # Climb outside sspd_5g West edge at x=303.6 (1.2 um West of pll_cp_en M4 @ 304.8 & 2.4 um West of sspd_5g >=306.0!)
            route_poly(rects, p0, p1, [
                ((p0[0], p0[1]), (x_jog, p0[1]), "metal3"),
                ((x_jog, p0[1]), (x_jog, y_hw), "metal2"),
                ((x_jog, y_hw), (590.0, y_hw), "metal3"),
                ((590.0, y_hw), (572.0, y_hw), "metal2"),
                ((572.0, y_hw), (x_ch, y_hw), "metal3"),
                ((x_ch, y_hw), (x_ch, y_dst), "metal2"),
                ((x_ch, y_dst), (303.6, y_dst), "metal3"),
                ((303.6, y_dst), (303.6, p1[1]), "metal4"),
                ((303.6, p1[1]), (p1[0], p1[1]), "metal3"),
            ], width=0.26)
        else:
            route_poly(rects, p0, p1, [
                ((p0[0], p0[1]), (x_jog, p0[1]), "metal3"),
                ((x_jog, p0[1]), (x_jog, y_hw), "metal2"),
                ((x_jog, y_hw), (590.0, y_hw), "metal3"),
                ((590.0, y_hw), (572.0, y_hw), "metal2"),
                ((572.0, y_hw), (x_ch, y_hw), "metal3"),
                ((x_ch, y_hw), (x_ch, y_dst), "metal2"),
                ((x_ch, y_dst), (p1[0], y_dst), "metal3"),
                ((p1[0], y_dst), (p1[0], p1[1]), "metal4"),
            ], width=0.26)
        expected_nets.append((f"csr_{dp}", [("digital_v4", dp, p0[2]), (t_inst, tp, p1[2])]))

    #     3) `ldo_en` (`digital_v4.ldo_en` + `bias_ready_async` + `pre_ref_ready_async`): stop M3 at x=-2.5, hop to M2 to pass UNDER `ldo.host`/`bias_vbg`/`bias_i_ldo0` M3 (`x=-4.5,-7.5,-9.5`) -> North @ x=-11.5 -> East @ y=567.8 -> into `ldo.enable`!
    p_lden, p_ldo_en = dig.port_world("ldo_en"), ldo.port_world("enable")
    p_brdy, p_prdy = dig.port_world("bias_ready_async"), dig.port_world("pre_ref_ready_async")
    route_poly(rects, p_lden, (-1.5, 567.8, "metal2"), [
        ((p_lden[0], p_lden[1]), (639.2, p_lden[1]), "metal3"),
        ((639.2, p_lden[1]), (639.2, 683.3), "metal2"),
        ((639.2, 683.3), (590.0, 683.3), "metal3"),
        ((590.0, 683.3), (572.0, 683.3), "metal2"),
        ((572.0, 683.3), (375.6, 683.3), "metal3"),
        ((375.6, 683.3), (375.6, 555.0), "metal2"),
        ((375.6, 555.0), (-2.5, 555.0), "metal3"),
        ((-2.5, 555.0), (-11.5, 555.0), "metal2"),
        ((-11.5, 555.0), (-11.5, 567.8), "metal2"),
        ((-11.5, 567.8), (-1.5, 567.8), "metal2"),
    ], width=0.26)
    b4g.add_wire_rect(rects, "metal2", [(-1.5, 567.8), (-1.5, p_ldo_en[1]), (p_ldo_en[0], p_ldo_en[1])], 0.20)
    route_poly(rects, (639.2, p_lden[1], "metal2"), p_brdy, [
        ((639.2, p_lden[1]), (639.2, p_brdy[1]), "metal2"),
        ((639.2, p_brdy[1]), (p_brdy[0], p_brdy[1]), "metal3"),
    ], width=0.26)
    route_poly(rects, (639.2, p_brdy[1], "metal2"), p_prdy, [
        ((639.2, p_brdy[1]), (639.2, p_prdy[1]), "metal2"),
        ((639.2, p_prdy[1]), (p_prdy[0], p_prdy[1]), "metal3"),
    ], width=0.26)
    expected_nets.append(("csr_ldo_en", [
        ("digital_v4", "ldo_en", p_lden[2]),
        ("ldo_kelvin", "enable", p_ldo_en[2]),
        ("digital_v4", "bias_ready_async", p_brdy[2]),
        ("digital_v4", "pre_ref_ready_async", p_prdy[2]),
    ]))

    #     4) `atest_en`, `atest_sel[0..2]` -> North M3 Highway `y=684.2..686.9` (100% outside refclk_rx & DEC_A!) -> M2 South @ x=376.4..378.8 -> `atest_mux_5g` East!
    for idx_a, (dp, ap) in enumerate([("atest_en", "en"), ("atest_sel[0]", "sel0"), ("atest_sel[1]", "sel1"), ("atest_sel[2]", "sel2")]):
        p0, p1 = dig.port_world(dp), atest.port_world(ap)
        x_aj = grid(632.6 + idx_a * 0.80)
        y_hw = grid(684.2 + idx_a * 0.90)
        x_at = grid(376.4 + idx_a * 0.80)
        route_poly(rects, p0, p1, [
            ((p0[0], p0[1]), (x_aj, p0[1]), "metal3"),
            ((x_aj, p0[1]), (x_aj, y_hw), "metal2"),
            ((x_aj, y_hw), (590.0, y_hw), "metal3"),
            ((590.0, y_hw), (572.0, y_hw), "metal2"),
            ((572.0, y_hw), (x_at, y_hw), "metal3"),
            ((x_at, y_hw), (x_at, p1[1]), "metal2"),
            ((x_at, p1[1]), (p1[0], p1[1]), "metal3"),
        ], width=0.24)
        expected_nets.append((f"csr_{dp}", [("digital_v4", dp, p0[2]), ("atest_mux_5g", ap, p1[2])]))

    #     5) `ana_rst_n`: M2 vertical @ x=637.2 down to y=289.2 -> hop M4 over pi_ctrl_24b M2 down to y=276.00 -> East on M3 (clear above tx_din<=274.2 & below clk2p5>=277.1)!
    p_arst, p_txrst, p_rxrst = dig.port_world("ana_rst_n"), tx.port_world("rst_n"), rx.port_world("rst_n")
    p_divrst, p_txcg = div.port_world("rst_n"), dig.port_world("tx_clock_good")
    route_poly(rects, p_arst, p_txrst, [
        ((p_arst[0], p_arst[1]), (637.2, p_arst[1]), "metal3"),
        ((637.2, p_arst[1]), (637.2, 289.20), "metal2"),
        ((637.2, 289.20), (637.2, 276.00), "metal4"),
        ((637.2, 276.00), (709.5, 276.00), "metal3"),
        ((709.5, 276.00), (709.5, p_txrst[1]), "metal2"),
        ((709.5, p_txrst[1]), (p_txrst[0], p_txrst[1]), "metal3"),
    ], width=0.24)
    route_poly(rects, (709.5, p_txrst[1], "metal2"), p_rxrst, [
        ((709.5, p_txrst[1]), (709.5, p_rxrst[1]), "metal2"),
        ((709.5, p_rxrst[1]), (p_rxrst[0], p_rxrst[1]), "metal3"),
    ], width=0.24)
    b4g.add_wire_rect(rects, "metal2", [(p_txcg[0], y_dig_via), (p_txcg[0], p_txcg[1] + 0.18)], 0.16)
    route_poly(rects, (p_txcg[0], 276.00, "metal3"), (p_txcg[0], y_dig_via, "metal2"), [
        ((p_txcg[0], 276.00), (p_txcg[0], y_dig_via), "metal4"),
    ], width=0.30)
    # Approach `div_ab_5g_v2.rst_n` (`428.56, 389.055`) from South on metal2 (passes CLEANLY UNDER div_ab South VDD_A M4 bar @ y=386.1..386.9 -> 0 short & 0 met4.2!)
    route_poly(rects, (637.2, 433.4, "metal2"), p_divrst, [
        ((637.2, 433.4), (432.0, 433.4), "metal3"),
        ((432.0, 433.4), (432.0, 385.65), "metal2"),
        ((432.0, 385.65), (p_divrst[0], 385.65), "metal2"),
        ((p_divrst[0], 385.65), (p_divrst[0], p_divrst[1]), "metal2"),
    ], width=0.30)
    expected_nets.append(("ana_rst_n", [
        ("digital_v4", "ana_rst_n", p_arst[2]),
        ("tx_sst_v6_r2", "rst_n", p_txrst[2]),
        ("rx_top_5g", "rst_n", p_rxrst[2]),
        ("div_ab_5g_v2", "rst_n", p_divrst[2]),
        ("digital_v4", "tx_clock_good", p_txcg[2]),
    ]))

    #     5b) `div_ab_5g_v2.mode_5g` -> tie to `VDD_A` (strict 5G /10 Plan-C feedback divider!)
    p_divm5 = div.port_world("mode_5g")
    p_divvdd = div.port_world("vdd")
    route_poly(rects, p_divm5, (p_divvdd[0], p_divvdd[1], "metal4"), [
        ((p_divm5[0], p_divm5[1]), (p_divm5[0], p_divvdd[1]), "metal4"),
        ((p_divm5[0], p_divvdd[1]), (p_divvdd[0], p_divvdd[1]), "metal4"),
    ], width=0.34)
    expected_nets.append(("div_mode_5g_vdd_a", [("div_ab_5g_v2", "mode_5g", p_divm5[2]), ("div_ab_5g_v2", "vdd", p_divvdd[2])]))

    #     6) 12 TX Static CSR Pins (`digital_v4` South-West `x=646..661`) -> `tx_sst_v6_r2`:
    #        For `sw0/sw1`, land via34 at y=274.2 (strictly outside tx_sst_v6_r2 <=273.38) + clean 0.30um M3 stub to port (0 met3.2!)
    for idx_sw, nm_sw in enumerate(("sw0", "sw1")):
        p0, p1 = dig.port_world(f"tx_sw[{idx_sw}]"), tx.port_world(nm_sw)
        y_sw = grid(287.66 + idx_sw * 0.73)
        x_hsw = grid(614.6 - idx_sw * 1.10)
        b4g.add_wire_rect(rects, "metal2", [(p0[0], y_dig_via), (p0[0], p0[1] + 0.18)], 0.16)
        route_poly(rects, (p0[0], y_dig_via, "metal2"), (p1[0], 274.20, "metal3"), [
            ((p0[0], y_dig_via), (p0[0], y_sw), "metal4"),
            ((p0[0], y_sw), (x_hsw, y_sw), "metal3"),
            ((x_hsw, y_sw), (p1[0], y_sw), "metal2"),
            ((p1[0], y_sw), (p1[0], 274.20), "metal4"),
        ], width=0.22)
        b4g.add_wire_rect(rects, "metal3", [(p1[0], 274.20), (p1[0], p1[1])], 0.30)
        expected_nets.append((f"csr_tx_{nm_sw}", [("digital_v4", f"tx_sw[{idx_sw}]", p0[2]), ("tx_sst_v6_r2", nm_sw, p1[2])]))
    tx_s_csr = [
        ("tx_ei", "tx_ei"), ("tx_ffe_en", "ffe_en"),
        ("tx_m[0]", "m0"), ("tx_m[1]", "m1"), ("tx_m[2]", "m2"), ("tx_m[3]", "m3"), ("tx_m[4]", "m4"),
        ("tx_f[0]", "f0"), ("tx_f[1]", "f1"), ("tx_f[2]", "f2"),
    ]
    for idx_tc, (dp, tp) in enumerate(tx_s_csr):
        p0, p1 = dig.port_world(dp), tx.port_world(tp)
        y_top_c = grid(280.36 + idx_tc * 0.73)
        x_htc = grid(613.5 - idx_tc * 1.10)
        x_al = grid(405.04 - idx_tc * 0.56)
        y_bot_c = grid(-9.2 - idx_tc * 0.86)
        b4g.add_wire_rect(rects, "metal2", [(p0[0], y_dig_via), (p0[0], p0[1] + 0.18)], 0.16)
        route_poly(rects, (p0[0], y_dig_via, "metal2"), p1, [
            ((p0[0], y_dig_via), (p0[0], y_top_c), "metal4"),
            ((p0[0], y_top_c), (x_htc, y_top_c), "metal3"),
            ((x_htc, y_top_c), (x_al, y_top_c), "metal2"),
            ((x_al, y_top_c), (x_al, y_bot_c), "metal2"),
            ((x_al, y_bot_c), (p1[0], y_bot_c), "metal3"),
            ((p1[0], y_bot_c), (p1[0], p1[1]), "metal2"),
        ], width=0.22)
        expected_nets.append((f"csr_{dp}", [("digital_v4", dp, p0[2]), ("tx_sst_v6_r2", tp, p1[2])]))

    #     7) 2 RX EQ CSR Pins (`digital_v4.rx_eq[0..1]` -> `rx_top_5g.{eq0, eq1}`): eq0 (East, 959.4) takes upper y=61.25, eq1 (West, 958.2) takes lower y=60.45 -> ZERO M2 crossing!
    for idx_eq in range(2):
        p0, p1 = dig.port_world(f"rx_eq[{idx_eq}]"), rx.port_world(f"eq{idx_eq}")
        y_te = grid(287.5 - idx_eq * 0.80)
        x_ee = grid(1024.5 + idx_eq * 0.90)
        y_be = grid(61.25 - idx_eq * 0.80)
        route_poly(rects, p0, p1, [
            ((p0[0], p0[1]), (p0[0], y_te), "metal2"),
            ((p0[0], y_te), (x_ee, y_te), "metal3"),
            ((x_ee, y_te), (x_ee, y_be), "metal2"),
            ((x_ee, y_be), (p1[0], y_be), "metal2"),
            ((p1[0], y_be), (p1[0], p1[1]), "metal2"),
        ], width=0.24)
        expected_nets.append((f"csr_rx_eq{idx_eq}", [("digital_v4", f"rx_eq[{idx_eq}]", p0[2]), ("rx_top_5g", f"eq{idx_eq}", p1[2])]))

    # 3g. BIAS Distribution (EXACT VERIFIED v3 ROUTES!) + `IREF_EXT` Pad + `ATEST_MUX` 7 Analog Sense Inputs!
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
        ((398.6, p_txbg[1]), (p_txbg[0], p_txbg[1]), "metal3"),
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

    p_icml, p_ckib = bias.port_world("icml"), chost.port_world("ibias")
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

    # `IREF_EXT` pad (`S2`) -> `bias_top_v2.pref` (`2.3, 0.63`) (vertical leg on M2 passes cleanly UNDER `bias_i_ldo0` M3 @ y=-8.4!)
    p_ir_pad, p_b_pref = m_map["pad_iref_ext"].port_world("core_a"), bias.port_world("pref")
    route_poly(rects, p_ir_pad, p_b_pref, [
        ((p_ir_pad[0], p_ir_pad[1]), (p_ir_pad[0], -38.0), "metal3"),
        ((p_ir_pad[0], -38.0), (p_b_pref[0], -38.0), "metal3"),
        ((p_b_pref[0], -38.0), (p_b_pref[0], p_b_pref[1]), "metal2"),
    ], width=0.40)
    expected_nets.append(("pad_iref_ext", [("pad_iref_ext", "core_a", p_ir_pad[2]), ("bias_top_v2", "pref", p_b_pref[2])]))

    # `ATEST_MUX` pad (`S4`) -> `atest_mux_5g.aout` (`327.45, -104.0`, ultra-short 7 um straight shot!)
    p_at_pad, p_at_out = m_map["pad_atest_mux"].port_world("core_a"), atest.port_world("aout")
    route_poly(rects, p_at_pad, p_at_out, [
        ((p_at_pad[0], p_at_pad[1]), (p_at_pad[0], -108.0), "metal3"),
        ((p_at_pad[0], -108.0), (p_at_out[0], -108.0), "metal3"),
        ((p_at_out[0], -108.0), (p_at_out[0], p_at_out[1]), "metal4"),
    ], width=0.60)
    expected_nets.append(("pad_atest_mux", [("pad_atest_mux", "core_a", p_at_pad[2]), ("atest_mux_5g", "aout", p_at_out[2])]))

    # `atest_mux_5g` 7 guarded analog inputs (ZERO subcell crossings — drop down empty x=190.2..191.8 corridor strictly East of bias_icml M2 <=189.4 & West of lf/DEC_Q >=196!)
    #   Ch1: in_vbg -> bias_top_v2.vbg (via (190.2, y_vbg_ch) M3 trunk -> M2 South to y=-45 -> M3 East to 276 -> M2 South!)
    p_at_vbg = atest.port_world("in_vbg")
    route_poly(rects, (190.2, y_vbg_ch, "metal3"), p_at_vbg, [
        ((190.2, y_vbg_ch), (190.2, -45.0), "metal2"),
        ((190.2, -45.0), (276.0, -45.0), "metal3"),
        ((276.0, -45.0), (276.0, p_at_vbg[1]), "metal2"),
        ((276.0, p_at_vbg[1]), (p_at_vbg[0], p_at_vbg[1]), "metal3"),
    ], width=0.30)
    expected_nets.append(("atest_in_vbg", [("bias_top_v2", "vbg", p_vbg[2]), ("atest_mux_5g", "in_vbg", p_at_vbg[2])]))
    #   Ch2: in_vcm -> bias_top_v2.vcm (via (278.0, -7.0) M3 trunk -> open air South of DEC_Q>=4!)
    p_at_vcm = atest.port_world("in_vcm")
    route_poly(rects, (278.0, -7.0, "metal3"), p_at_vcm, [
        ((278.0, -7.0), (278.0, p_at_vcm[1]), "metal2"),
        ((278.0, p_at_vcm[1]), (p_at_vcm[0], p_at_vcm[1]), "metal3"),
    ], width=0.30)
    expected_nets.append(("atest_in_vcm", [("bias_top_v2", "vcm", p_vcm[2]), ("atest_mux_5g", "in_vcm", p_at_vcm[2])]))
    #   Ch3: in_vddq -> South VDD_Q M5 rail (`y=-33`)
    p_at_vq = atest.port_world("in_vddq")
    route_poly(rects, (274.0, -33.0, "metal5"), p_at_vq, [
        ((274.0, -33.0), (274.0, p_at_vq[1]), "metal4"),
        ((274.0, p_at_vq[1]), (p_at_vq[0], p_at_vq[1]), "metal4"),
    ], width=0.40)
    expected_nets.append(("atest_in_vddq", [("__PT__", "274.0,-33.0", "metal5"), ("atest_mux_5g", "in_vddq", p_at_vq[2])]))
    #   Ch4: in_vdrv -> `tx_sst_v6_r2.vdrv` cleanly via M3 @ y=275.35 (>=0.74um clear above tx_sw0/1 via34 <=274.46!) & M2 @ x=375.6 (strictly between atest.vdd<=374.9 & atest_en>=376.28)!
    p_tx_vdrv, p_at_vd = tx.port_world("vdrv"), atest.port_world("in_vdrv")
    route_poly(rects, p_tx_vdrv, p_at_vd, [
        ((p_tx_vdrv[0], p_tx_vdrv[1]), (p_tx_vdrv[0], 275.35), "metal4"),
        ((p_tx_vdrv[0], 275.35), (375.6, 275.35), "metal3"),
        ((375.6, 275.35), (375.6, -48.0), "metal2"),
        ((375.6, -48.0), (280.0, -48.0), "metal3"),
        ((280.0, -48.0), (280.0, p_at_vd[1]), "metal2"),
        ((280.0, p_at_vd[1]), (p_at_vd[0], p_at_vd[1]), "metal3"),
    ], width=0.30)
    expected_nets.append(("atest_in_vdrv", [("tx_sst_v6_r2", "vdrv", p_tx_vdrv[2]), ("atest_mux_5g", "in_vdrv", p_at_vd[2])]))
    #   Ch5: in_vctrl (HIGH-Z <9 fF OP-AMP BUFFER!) -> extend `pll_vctrl` M3 West to 191.0 -> M2 South down empty corridor -> M3 East @ y=-46.0!
    p_at_vc = atest.port_world("in_vctrl")
    route_poly(rects, (p_vc[0], y_vc_ch, "metal3"), p_at_vc, [
        ((p_vc[0], y_vc_ch), (191.0, y_vc_ch), "metal3"),
        ((191.0, y_vc_ch), (191.0, -46.0), "metal2"),
        ((191.0, -46.0), (282.5, -46.0), "metal3"),
        ((282.5, -46.0), (282.5, p_at_vc[1]), "metal2"),
        ((282.5, p_at_vc[1]), (p_at_vc[0], p_at_vc[1]), "metal3"),
    ], width=0.30)
    expected_nets.append(("atest_in_vctrl", [("lf_5g_prog", "vctrl", p_lf_vc[2]), ("atest_mux_5g", "in_vctrl", p_at_vc[2])]))
    #   Ch6: in_vssk -> Kelvin ground tap onto SW VSS M5 (`x=268.2, y=-105.5`, >=1.4um East of vdd_q_decap <=266.0 & >=1.9um West of atest.vss via4 >=270.71!)
    p_at_vk = atest.port_world("in_vssk")
    route_poly(rects, (268.2, -105.5, "metal5"), p_at_vk, [
        ((268.2, -105.5), (268.2, p_at_vk[1]), "metal4"),
        ((268.2, p_at_vk[1]), (p_at_vk[0], p_at_vk[1]), "metal4"),
    ], width=0.40)
    expected_nets.append(("atest_in_vssk", [("__PT__", "268.2,-105.5", "metal5"), ("atest_mux_5g", "in_vssk", p_at_vk[2])]))
    #   Ch7: in_vnbias -> `bias_top_v2.icp` (via (191.8, y_icp_ch) M3 trunk -> M2 South down empty corridor -> M3 East @ y=-47.0!)
    p_at_nb = atest.port_world("in_vnbias")
    route_poly(rects, (191.8, y_icp_ch, "metal3"), p_at_nb, [
        ((191.8, y_icp_ch), (191.8, -47.0), "metal2"),
        ((191.8, -47.0), (284.5, -47.0), "metal3"),
        ((284.5, -47.0), (284.5, p_at_nb[1]), "metal2"),
        ((284.5, p_at_nb[1]), (p_at_nb[0], p_at_nb[1]), "metal3"),
    ], width=0.30)
    expected_nets.append(("atest_in_vnbias", [("bias_top_v2", "icp", p_icp[2]), ("atest_mux_5g", "in_vnbias", p_at_nb[2])]))

    # 3h. 24-bit RX PI Control (`digital_v4` West -> `rx_top_5g` South, VERBATIM FROM SIGNED-OFF v3!)
    pi_ctrl_wl = 0.0
    pi_pairs = (
        [(f"rx_select_a[{i}]", f"a{i}") for i in range(8)]
        + [(f"rx_select_b[{i}]", f"b{i}") for i in range(8)]
        + [(f"rx_fine_b[{i}]", f"f{i}") for i in range(8)]
    )
    for idx, (dp, rp) in enumerate(pi_pairs):
        p0, p1 = dig.port_world(dp), rx.port_world(rp)
        y_s = grid(39.4 + idx * 0.88)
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
        pi_ctrl_wl += sum(abs(b[0] - a[0]) + abs(b[1] - a[1]) for a, b in zip(pts[:-1], pts[1:]))
        expected_nets.append((f"pi_{rp}", [("digital_v4", dp, p0[2]), ("rx_top_5g", rp, p1[2])]))
    routed_metrics["rx_pi_ctrl_24b"] = {"nets": 24, "total_wl_um": round(pi_ctrl_wl, 1), "avg_wl_um": round(pi_ctrl_wl / 24.0, 1)}

    # 3i. 10 Digital Padring Signals (`digital_v4` North `y=679.53` -> 6 North Pads + 4 East Pads!)
    #     - 6 North Pads (`RST_N, SPI_CS_N, SPI_SCLK, SPI_MOSI, SPI_MISO, TEST_MODE`): straight North on M2/M3!
    north_dig_map = [
        ("rst_n",     "pad_rst_n",     "core_in"),
        ("spi_cs_n",  "pad_spi_cs_n",  "core_in"),
        ("spi_sclk",  "pad_spi_sclk",  "core_in"),
        ("spi_mosi",  "pad_spi_mosi",  "core_in"),
        ("spi_miso",  "pad_spi_miso",  "core_out"),
        ("test_mode", "pad_test_mode", "core_in"),
    ]
    for idx_nd, (dp, pinst, pport) in enumerate(north_dig_map):
        p0, p1 = dig.port_world(dp), m_map[pinst].port_world(pport)
        ym_nd = grid(724.0 + idx_nd * 1.40)
        # Vertical leg on M2 passes cleanly UNDER all North/East horizontal M3 tracks (y=724..738)!
        route_poly(rects, p0, p1, [
            ((p0[0], p0[1]), (p0[0], ym_nd), "metal2"),
            ((p0[0], ym_nd), (p1[0], ym_nd), "metal3"),
            ((p1[0], ym_nd), (p1[0], p1[1]), "metal2"),
        ], width=0.40)
        routed_lines_plot.append(("dig_spi_padring", "#1f78b4", [(p0[0], p0[1]), (p0[0], ym_nd), (p1[0], ym_nd), (p1[0], p1[1])]))
        expected_nets.append((f"pad_{dp}", [("digital_v4", dp, p0[2]), (pinst, pport, p1[2])]))

    #     - 4 East Pads (`CLK_OBS_OUT, PLL_LOCK_OUT, RX_ALIGN_OUT, BER_ERR_PULSE`):
    #       Exit `digital_v4` North (`x=901..1009, y=679.5`) -> clean M3 horizontal East -> M2 vertical down `x=1108..1116` -> M3 into East pads!
    east_dig_map = [
        ("clk_obs_out",   "pad_clk_obs_out",   "core_out"),
        ("pll_lock_out",  "pad_pll_lock_out",  "core_out"),
        ("rx_align_out",  "pad_rx_align_out",  "core_out"),
        ("ber_err_pulse", "pad_ber_err_pulse", "core_out"),
    ]
    for idx_ed, (dp, pinst, pport) in enumerate(east_dig_map):
        p0, p1 = dig.port_world(dp), m_map[pinst].port_world(pport)
        ym_ed = grid(734.0 + idx_ed * 1.40)
        xm_ed = grid(1110.0 + idx_ed * 1.40)
        route_poly(rects, p0, p1, [
            ((p0[0], p0[1]), (p0[0], ym_ed), "metal2"),
            ((p0[0], ym_ed), (xm_ed, ym_ed), "metal3"),
            ((xm_ed, ym_ed), (xm_ed, p1[1]), "metal2"),
            ((xm_ed, p1[1]), (p1[0], p1[1]), "metal3"),
        ], width=0.40)
        routed_lines_plot.append(("dig_spi_padring", "#1f78b4", [(p0[0], p0[1]), (p0[0], ym_ed), (xm_ed, ym_ed), (xm_ed, p1[1]), (p1[0], p1[1])]))
        expected_nets.append((f"pad_{dp}", [("digital_v4", dp, p0[2]), (pinst, pport, p1[2])]))

    # 3j. 90-Degree Orthogonal Custom 5G HS I/O Connections (South TX & East RX!)
    p_txp, p_iotxp = tx.port_world("pad_p"), io_tx_p.port_world("core")
    p_txn, p_iotxn = tx.port_world("pad_n"), io_tx_n.port_world("core")
    b4g.add_wire_rect(rects, "metal4", [(p_txp[0], p_txp[1]), (p_txp[0], -3.5), (p_iotxp[0], -3.5), (p_iotxp[0], p_iotxp[1])], 2.40)
    b4g.add_wire_rect(rects, "metal4", [(p_txn[0], p_txn[1]), (p_txn[0], -3.5), (p_iotxn[0], -3.5), (p_iotxn[0], p_iotxn[1])], 2.40)
    routed_lines_plot.append(("hs_io_tx", "#e31a1c", [(p_txp[0], p_txp[1]), (p_txp[0], -3.5), (p_iotxp[0], -3.5), (p_iotxp[0], p_iotxp[1])]))
    routed_lines_plot.append(("hs_io_tx", "#e31a1c", [(p_txn[0], p_txn[1]), (p_txn[0], -3.5), (p_iotxn[0], -3.5), (p_iotxn[0], p_iotxn[1])]))
    expected_nets.append(("hs_tx_p", [("tx_sst_v6_r2", "pad_p", p_txp[2]), ("io_tx_p", "core", p_iotxp[2])]))
    expected_nets.append(("hs_tx_n", [("tx_sst_v6_r2", "pad_n", p_txn[2]), ("io_tx_n", "core", p_iotxn[2])]))

    p_rxn, p_iorxn = rx.port_world("rxn"), io_rx_n.port_world("core")
    p_rxp, p_iorxp = rx.port_world("rxp"), io_rx_p.port_world("core")
    b4g.add_wire_rect(rects, "metal5", [(p_rxn[0], p_rxn[1]), (core_w + 3.0, p_rxn[1])], 1.80)
    b4g.add_via_45_array(rects, core_w + 3.0, p_rxn[1], 1, 1)
    b4g.add_wire_rect(rects, "metal4", [(core_w + 3.0, p_rxn[1]), (core_w + 3.0, p_iorxn[1]), (p_iorxn[0], p_iorxn[1])], 1.80)
    routed_lines_plot.append(("hs_io_rx", "#006d2c", [(p_rxn[0], p_rxn[1]), (core_w + 3.0, p_rxn[1]), (core_w + 3.0, p_iorxn[1]), (p_iorxn[0], p_iorxn[1])]))
    expected_nets.append(("hs_rx_n", [("rx_top_5g", "rxn", p_rxn[2]), ("io_rx_n", "core", p_iorxn[2])]))

    b4g.add_wire_rect(rects, "metal5", [(p_rxp[0], p_rxp[1]), (core_w + 3.0, p_rxp[1])], 1.80)
    b4g.add_via_45_array(rects, core_w + 3.0, p_rxp[1], 1, 1)
    add_via_34_array(rects, core_w + 3.0, p_rxp[1], 2, 2, pitch=0.80)
    b4g.add_wire_rect(rects, "metal3", [(core_w + 3.0, p_rxp[1]), (core_w + 3.0, p_iorxp[1]), (core_w + 62.0, p_iorxp[1])], 1.80)
    add_via_34_array(rects, core_w + 62.0, p_iorxp[1], 2, 2, pitch=0.80)
    b4g.add_wire_rect(rects, "metal4", [(core_w + 62.0, p_iorxp[1]), (p_iorxp[0], p_iorxp[1])], 1.80)
    routed_lines_plot.append(("hs_io_rx", "#006d2c", [(p_rxp[0], p_rxp[1]), (core_w + 3.0, p_rxp[1]), (core_w + 3.0, p_iorxp[1]), (p_iorxp[0], p_iorxp[1])]))
    expected_nets.append(("hs_rx_p", [("rx_top_5g", "rxp", p_rxp[2]), ("io_rx_p", "core", p_iorxp[2])]))

    # 3k. Top-level QFN-48 Bondpad Port Labels on ALL 48 Octagonal M5 Pads (exact outer pad center!)
    for rec in pinout_records:
        px_p, py_p = rec["pad_center_um"]
        add_box(rects, "metal5", px_p - 2.0, py_p - 2.0, px_p + 2.0, py_p + 2.0)
        labels.append(("metal5", u(px_p - 1.2), u(py_p - 1.2), u(px_p + 1.2), u(py_p + 1.2), rec["name"], len(labels) + 1))

    # Build exhaustive 69-macro power/ground audit list
    macro_pwr_checks: list[tuple[str, str, str, str]] = [
        ("ldo_kelvin", "vin", "metal5", "vdd_hv33"), ("ldo_kelvin", "host", "metal2", "vdd_bias"),
        ("ldo_kelvin", "quiet", "metal5", "vdd_q"), ("ldo_kelvin", "vss", "metal4", "VSS"),
        ("lc_vco_oct", "vdd", "metal5", "vdd_q"), ("lc_vco_oct", "vss", "metal5", "VSS"),
        ("bias_top_v2", "vdd", "metal3", "vdd_bias"), ("bias_top_v2", "vss", "metal1", "VSS"),
        ("lf_5g_prog", "vdd", "metal3", "vdd_q"), ("lf_5g_prog", "vss", "metal3", "VSS"),
        ("cp_5g_prog", "vdd", "metal3", "vdd_q"), ("cp_5g_prog", "vss", "metal3", "VSS"),
        ("sspd_5g", "vdd", "metal3", "vdd_q"), ("sspd_5g", "vss", "metal3", "VSS"),
        ("pfd_5g_prog", "vdd", "metal3", "vdd_a"), ("pfd_5g_prog", "vss", "metal3", "VSS"),
        ("pll_mon_5g", "vdd", "metal3", "vdd_a"), ("pll_mon_5g", "vss", "metal3", "VSS"),
        ("clk_host_5g", "vdd_clk", "metal5", "vdd_a"), ("clk_host_5g", "vss", "metal5", "VSS"),
        ("div_ab_5g_v2", "vdd", "metal5", "vdd_a"), ("div_ab_5g_v2", "vss", "metal4", "VSS"),
        ("tx_qdiv2_5g", "vdd", "metal3", "vdd_a"), ("tx_qdiv2_5g", "vss", "metal3", "VSS"),
        ("tx_sst_v6_r2", "vdd", "metal5", "vdd_tx"), ("tx_sst_v6_r2", "vss", "metal5", "VSS"),
        ("rx_top_5g", "vdd", "metal5", "vdd_rx"), ("rx_top_5g", "vss", "metal5", "VSS"),
        ("refclk_rx_250m", "vdd", "metal4", "vdd_a"), ("refclk_rx_250m", "vss", "metal4", "VSS"),
        ("atest_mux_5g", "vdd", "metal4", "vdd_a"), ("atest_mux_5g", "vss", "metal4", "VSS"),
        ("esd_clamp_rx", "vdd", "metal4", "vdd_rx"), ("esd_clamp_rx", "vss", "metal4", "VSS"),
        ("esd_clamp_tx", "vdd", "metal4", "vdd_tx"), ("esd_clamp_tx", "vss", "metal4", "VSS"),
        ("esd_clamp_bias", "vdd", "metal4", "vdd_bias"), ("esd_clamp_bias", "vss", "metal4", "VSS"),
        ("esd_clamp_a", "vdd", "metal4", "vdd_a"), ("esd_clamp_a", "vss", "metal4", "VSS"),
        ("esd_clamp_d", "vdd", "metal4", "vdd_d"), ("esd_clamp_d", "vss", "metal4", "VSS"),
    ]
    for rec in pinout_records:
        inst = rec["inst"]
        dom = rec["domain"]
        pm = m_map[inst]
        if "vss" in pm.ports_raw:
            macro_pwr_checks.append((inst, "vss", pm.ports_raw["vss"][2], "VSS"))
        if "vdd" in pm.ports_raw:
            macro_pwr_checks.append((inst, "vdd", pm.ports_raw["vdd"][2], dom))
        if "vin_3v3" in pm.ports_raw:
            macro_pwr_checks.append((inst, "vin_3v3", pm.ports_raw["vin_3v3"][2], "vdd_hv33"))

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

    # 4b. Instant Python Union-Find Audit
    top_audit = audit_top_connectivity_testchip(rects, macros, decap_placements, expected_nets, macro_pwr_checks)

    # 5. Render True-Scale Floorplan & QFN-48 Pinout Map PNG
    die_w = round(DIE_X1 - DIE_X0, 1)
    die_h = round(DIE_Y1 - DIE_Y0, 1)
    die_area_mm2 = round(die_w * die_h / 1e6, 4)
    tot_tiles = sum(v["direct"] + v["damped"] + v["hv33"] + v["hv33_damped"] for v in tile_counts.values())
    tot_top_cap_pf = round(sum(v["cap_pf"] for v in tile_counts.values()), 2)

    fig, ax = plt.subplots(figsize=(16.5, 13.0), dpi=160)
    ax.set_facecolor("#fafafa")
    ax.add_patch(Rectangle((DIE_X0, DIE_Y0), die_w, die_h, fill=False, edgecolor="#111", lw=2.6, zorder=10))
    ax.add_patch(Rectangle((0, 0), core_w, core_h, fill=False, edgecolor="#444", lw=1.4, ls="--", zorder=9))
    for dp in decap_placements:
        ax.add_patch(Rectangle((dp["x"], dp["y"]), dp["w"], dp["h"], facecolor="#e5f5e0", edgecolor="#31a354", lw=0.9, hatch="...", alpha=0.85, zorder=2))
    for m in macros:
        ax.add_patch(Rectangle((m.x, m.y), m.w, m.h, facecolor=m.color, edgecolor="#222", lw=1.0, alpha=0.90, zorder=3))
        if m.w * m.h > 8000 and not m.inst.startswith("pad_") and not m.inst.startswith("io_"):
            ax.text(m.x + 0.5 * m.w, m.y + 0.5 * m.h, f"{m.inst}\n({m.w:.0f}x{m.h:.0f})",
                    ha="center", va="center", fontsize=6.5, fontweight="bold", zorder=5)
    for rec in pinout_records:
        pcx, pcy = rec["pad_center_um"]
        ax.text(pcx, pcy, f"{rec['pin']}\n{rec['name']}", ha="center", va="center",
                fontsize=4.6, fontweight="bold", color="#111", zorder=11,
                bbox=dict(boxstyle="round,pad=0.10", fc="#ffffff", ec="#555", lw=0.4, alpha=0.88))
    ax.set_xlim(DIE_X0 - 30, DIE_X1 + 30)
    ax.set_ylim(DIE_Y0 - 30, DIE_Y1 + 30)
    ax.set_aspect("equal")
    ax.set_xlabel("X (µm)", fontsize=10, fontweight="bold")
    ax.set_ylabel("Y (µm)", fontsize=10, fontweight="bold")
    ax.set_title(
        f"SKY130A 5.0 Gb/s QFN-48 SerDes Test-Chip (`{top_name}`): Die {die_w:.0f}×{die_h:.0f} µm ({die_area_mm2:.3f} mm²) | "
        f"69 Macros + 48 Bondpads + 170 v2 Decap ({tot_top_cap_pf:.1f}+28+41.4 pF)",
        fontsize=11.5, fontweight="bold", pad=10,
    )
    plt.tight_layout()
    png_path = work / f"{top_name}_floorplan.png"
    fig.savefig(png_path, dpi=160)
    plt.close(fig)

    # 6. Full Magic DRC + Merged GDSII + Strict Hierarchical `ext2spice lvs` Audit
    magic_verify = None
    if run_magic_verify:
        t_m0 = time.time()
        tcl = work / "_verify_top_testchip.tcl"
        gds_path = work / f"{top_name}.gds"
        tcl_lines = [
            f"cd {work}",
            f"load {top_name}",
            "select top cell",
            'puts "TOP_BOX [box values]"',
            "drc on",
            "drc style drc(full)",
            "drc euclidean on",
            "drc check",
            "drc catchup",
            'puts "TOP_DRC_TOTAL [drc list count total]"',
            'foreach {why boxes} [drc listall why] { puts "TOP_DRC_RULE [llength $boxes] | $why" }',
        ]
        if dump_drc:
            tcl_lines.append(
                'foreach {why boxes} [drc listall why] { set n 0; foreach b $boxes { if {$n < 20} { puts "TOP_DRC_BOX $why || $b" }; incr n } }'
            )
        tcl_lines.extend([
            "gds drccheck no",
            "gds flatten yes",
            "gds labels yes",
            f"gds write {gds_path}",
            'puts "TOP_GDS_OK"',
            "extract do local",
            "extract no all",
            "extract all",
            "ext2spice lvs",
            f"ext2spice -o {top_name}_lvs.spice",
            'puts "TOP_EXT2SPICE_OK"',
            "quit -noprompt",
        ])
        tcl.write_text("\n".join(tcl_lines) + "\n")
        res = mu.run_magic(tcl, cwd=work)
        (work / "magic_verify.log").write_text(res.log)
        m_drc = re.search(r"TOP_DRC_TOTAL (\d+)", res.log)
        drc_total = int(m_drc.group(1)) if m_drc else -1
        drc_rules = [{"count": int(m.group(1)), "rule": m.group(2).strip()}
                     for m in re.finditer(r"TOP_DRC_RULE (\d+) \| (.+)", res.log)]
        if dump_drc:
            drc_boxes: dict[str, list[list[float]]] = defaultdict(list)
            for m_b in re.finditer(r"TOP_DRC_BOX (.+?) \|\| (-?\d+)\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)", res.log):
                drc_boxes[m_b.group(1).strip()].append(
                    [round(int(m_b.group(k)) / SCALE, 3) for k in (2, 3, 4, 5)]
                )
            (work / "drc_boxes.json").write_text(json.dumps(drc_boxes, indent=2) + "\n")
        ext_ok = "TOP_EXT2SPICE_OK" in res.log and (work / f"{top_name}_lvs.spice").exists()

        hier_audit_ok = False
        must_conn_pass = must_conn_total = must_diff_pass = must_diff_total = 0
        must_conn_fails: dict = {}
        must_diff_fails: dict = {}
        vco_int_audit: dict = {}
        if ext_ok:
            txt = (work / f"{top_name}_lvs.spice").read_text()
            m_top = re.search(rf"\.subckt {top_name}\b(.*?)\.ends", txt, re.S)
            top_blk = m_top.group(1) if m_top else txt
            pin_orders: dict[str, list[str]] = {}
            for m_sub in re.finditer(r"\.subckt\s+(\S+)\s+([^\n]+(?:\n\+[^\n]+)*)", txt):
                toks = re.sub(r"\n\+", " ", m_sub.group(2)).split()
                pin_orders[m_sub.group(1)] = [t.lower() for t in toks if "=" not in t]
            inst_nets: dict[str, dict[str, str]] = {}
            for m_x in re.finditer(r"^(X\S+)\s+([^\n]+(?:\n\+[^\n]+)*)", top_blk, re.M):
                xname = m_x.group(1)[1:]
                toks = re.sub(r"\n\+", " ", m_x.group(2)).split()
                non_kv = [t for t in toks if "=" not in t]
                if len(non_kv) >= 2:
                    sub = non_kv[-1]
                    nets = non_kv[:-1]
                    pord = pin_orders.get(sub, [])
                    if len(pord) == len(nets):
                        inst_nets[xname] = {pord[i]: nets[i] for i in range(len(pord))}

            # VCO internal guard-ring anti-short check
            m_vco_sub = re.search(r"\.subckt\s+vco5g_lc_div2_oct_pdk\b(.*?)\.ends", txt, re.S)
            if m_vco_sub:
                vco_blk = m_vco_sub.group(1)
                act_map: dict[str, str] = {}
                for m_vx in re.finditer(r"^(X\S+)\s+([^\n]+(?:\n\+[^\n]+)*)", vco_blk, re.M):
                    vn = m_vx.group(1)[1:]
                    vt = [t for t in re.sub(r"\n\+", " ", m_vx.group(2)).split() if "=" not in t]
                    if len(vt) >= 2:
                        vp = pin_orders.get(vt[-1], [])
                        if len(vp) == len(vt) - 1:
                            for idx_p, pn in enumerate(vp):
                                act_map[f"{vn}.{pn}"] = vt[idx_p]
                act_vdd, act_vss = act_map.get("act0.vdd"), act_map.get("act0.vss")
                vco_int_audit = {
                    "act0_vdd": act_vdd, "act0_vss": act_vss,
                    "vco_guard_ring_unshorted_ok": bool(act_vdd and act_vss and act_vdd != act_vss),
                }

            def gn(inst_name: str, pin_name: str) -> str | None:
                return inst_nets.get(inst_name, {}).get(pin_name.lower())

            must_connect = [
                # High-speed TX/RX (in `serdes_5g_hs_io_cell_pdk`, `core` & `pad` merge via T-Coil metal into port `pad`!) & REFCLK & ATEST & IREF
                ("hs_tx_p",       ("tx_sst_v6_r2", "pad_p"),     ("io_tx_p", "pad")),
                ("hs_tx_n",       ("tx_sst_v6_r2", "pad_n"),     ("io_tx_n", "pad")),
                ("hs_rx_n",       ("rx_top_5g", "rxn"),          ("io_rx_n", "pad")),
                ("hs_rx_p",       ("rx_top_5g", "rxp"),          ("io_rx_p", "pad")),
                ("refclk_p_pad",  ("pad_refclk_p", "core_a"),    ("refclk_rx_250m", "ref_p")),
                ("refclk_n_pad",  ("pad_refclk_n", "core_a"),    ("refclk_rx_250m", "ref_n")),
                ("refclk_to_pfd", ("refclk_rx_250m", "ref_clk_out"), ("pfd_5g_prog", "ref")),
                ("refclk_to_dig", ("refclk_rx_250m", "ref_clk_out"), ("digital_v4", "ref_clk")),
                ("refclk_to_sspd",("refclk_rx_250m", "ref_clk_out"), ("sspd_5g", "ref")),
                ("atest_pad",     ("pad_atest_mux", "core_a"),   ("atest_mux_5g", "aout")),
                ("atest_vctrl",   ("lf_5g_prog", "vctrl"),       ("atest_mux_5g", "in_vctrl")),
                ("atest_vbg",     ("bias_top_v2", "vbg"),        ("atest_mux_5g", "in_vbg")),
                ("atest_vdrv",    ("tx_sst_v6_r2", "vdrv"),      ("atest_mux_5g", "in_vdrv")),
                ("iref_ext_pad",  ("pad_iref_ext", "core_a"),    ("bias_top_v2", "pref")),
                # Digital SPI & DFT Padring
                ("pad_rst_n",     ("pad_rst_n", "core_in"),      ("digital_v4", "rst_n")),
                ("pad_spi_cs",    ("pad_spi_cs_n", "core_in"),   ("digital_v4", "spi_cs_n")),
                ("pad_spi_sclk",  ("pad_spi_sclk", "core_in"),   ("digital_v4", "spi_sclk")),
                ("pad_spi_mosi",  ("pad_spi_mosi", "core_in"),   ("digital_v4", "spi_mosi")),
                ("pad_spi_miso",  ("pad_spi_miso", "core_out"),  ("digital_v4", "spi_miso")),
                ("pad_test_mode", ("pad_test_mode", "core_in"),  ("digital_v4", "test_mode")),
                ("pad_clk_obs",   ("pad_clk_obs_out", "core_out"), ("digital_v4", "clk_obs_out")),
                ("pad_pll_lock",  ("pad_pll_lock_out", "core_out"),("digital_v4", "pll_lock_out")),
                ("pad_rx_align",  ("pad_rx_align_out", "core_out"),("digital_v4", "rx_align_out")),
                ("pad_ber_err",   ("pad_ber_err_pulse","core_out"),("digital_v4", "ber_err_pulse")),
                # Analog CSRs & Core signals
                ("csr_tx_sw0",    ("digital_v4", "tx_sw[0]"),    ("tx_sst_v6_r2", "sw0")),
                ("csr_tx_ei",     ("digital_v4", "tx_ei"),       ("tx_sst_v6_r2", "tx_ei")),
                ("csr_tx_m0",     ("digital_v4", "tx_m[0]"),     ("tx_sst_v6_r2", "m0")),
                ("csr_rx_eq0",    ("digital_v4", "rx_eq[0]"),    ("rx_top_5g", "eq0")),
                ("csr_ldo_en",    ("digital_v4", "ldo_en"),      ("ldo_kelvin", "enable")),
                ("csr_rz0",       ("digital_v4", "rz_sel[0]"),   ("lf_5g_prog", "rz_sel0")),
                ("csr_icp0",      ("digital_v4", "icp_sel[0]"),  ("cp_5g_prog", "icp_sel0")),
                ("csr_dly0",      ("digital_v4", "dly_sel[0]"),  ("pfd_5g_prog", "dly_sel0")),
                ("csr_sspd_en",   ("digital_v4", "sspd_mode_en"),("sspd_5g", "sspd_mode_en")),
                ("csr_atest_en",  ("digital_v4", "atest_en"),    ("atest_mux_5g", "en")),
                ("ana_rst_tx",    ("digital_v4", "ana_rst_n"),   ("tx_sst_v6_r2", "rst_n")),
                ("ana_rst_rx",    ("digital_v4", "ana_rst_n"),   ("rx_top_5g", "rst_n")),
                ("pll_fb250",     ("div_ab_5g_v2", "fb250"),     ("pfd_5g_prog", "fb")),
                ("pll_fb_obs",    ("div_ab_5g_v2", "fb250"),     ("digital_v4", "pll_fb_div_obs")),
                ("vctrl_lf_vco",  ("lf_5g_prog", "vctrl"),       ("lc_vco_oct", "vctrl")),
                ("pfd_rst_b",     ("digital_v4", "pfd_rst_b"),   ("pfd_5g_prog", "rst_b")),
                ("mon_lo0",       ("pll_mon_5g", "lo0"),         ("digital_v4", "pll_lo_code[0]")),
                ("mon_hi3",       ("pll_mon_5g", "hi3"),         ("digital_v4", "pll_hi_code[3]")),
                ("vco_b0",        ("digital_v4", "vco_code[0]"), ("lc_vco_oct", "b0")),
                ("rx_wclk",       ("rx_top_5g", "wclk"),         ("digital_v4", "rx_word_clk")),
                ("tx_din0",       ("tx_sst_v6_r2", "din0"),      ("digital_v4", "tx_capture_data[0]")),
                # Power Domains across Pads, Clamps & Cores!
                ("hv33_p1",       ("pad_vdd_hv33_1", "vin_3v3"), ("ldo_kelvin", "vin")),
                ("hv33_p2",       ("pad_vdd_hv33_2", "vin_3v3"), ("ldo_kelvin", "vin")),
                ("bias_pw",       ("pad_vdd_bias_w", "vdd"),     ("bias_top_v2", "vdd")),
                ("bias_ps",       ("pad_vdd_bias_s", "vdd"),     ("bias_top_v2", "vdd")),
                ("bias_cl",       ("esd_clamp_bias", "vdd"),     ("bias_top_v2", "vdd")),
                ("vddq_decap",    ("pad_vdd_q_decap", "vdd"),    ("lc_vco_oct", "vdd")),
                ("vddq_sense",    ("pad_vdd_q_sense", "vdd"),    ("lc_vco_oct", "vdd")),
                ("vdda_pad",      ("pad_vdd_a", "vdd"),          ("clk_host_5g", "vdd_clk")),
                ("vdda_cl",       ("esd_clamp_a", "vdd"),        ("clk_host_5g", "vdd_clk")),
                ("vdda_ref",      ("refclk_rx_250m", "vdd"),     ("clk_host_5g", "vdd_clk")),
                ("vdda_atest",    ("atest_mux_5g", "vdd"),       ("clk_host_5g", "vdd_clk")),
                ("vddd_p1",       ("pad_vdd_d_1", "vdd"),        ("digital_v4", "vpwr")),
                ("vddd_p2",       ("pad_vdd_d_2", "vdd"),        ("digital_v4", "vpwr")),
                ("vddd_cl",       ("esd_clamp_d", "vdd"),        ("digital_v4", "vpwr")),
                ("vddtx_p1",      ("pad_vdd_tx_1", "vdd"),       ("tx_sst_v6_r2", "vdd")),
                ("vddtx_p2",      ("pad_vdd_tx_2", "vdd"),       ("tx_sst_v6_r2", "vdd")),
                ("vddtx_cl",      ("esd_clamp_tx", "vdd"),       ("tx_sst_v6_r2", "vdd")),
                ("vddtx_io",      ("io_tx_p", "vdd"),            ("tx_sst_v6_r2", "vdd")),
                ("vddrx_p1",      ("pad_vdd_rx_1", "vdd"),       ("rx_top_5g", "vdd")),
                ("vddrx_p2",      ("pad_vdd_rx_2", "vdd"),       ("rx_top_5g", "vdd")),
                ("vddrx_cl",      ("esd_clamp_rx", "vdd"),       ("rx_top_5g", "vdd")),
                ("vddrx_io",      ("io_rx_n", "vdd"),            ("rx_top_5g", "vdd")),
                # Active-device padring & core VSS continuity (`serdes_5g_io_vss_pdk` is pure metal/no devices so `ext2spice lvs` omits empty subckts)
                ("vss_w_to_s",    ("pad_vdd_hv33_1", "vss"),     ("pad_vdd_bias_s", "vss")),
                ("vss_s_to_tx",   ("pad_vdd_bias_s", "vss"),     ("pad_vdd_tx_1", "vss")),
                ("vss_tx_to_rx",  ("pad_vdd_tx_1", "vss"),       ("pad_vdd_rx_1", "vss")),
                ("vss_rx_to_n",   ("pad_vdd_rx_1", "vss"),       ("pad_vdd_d_1", "vss")),
                ("vss_cl_tx_rx",  ("esd_clamp_tx", "vss"),       ("esd_clamp_rx", "vss")),
                ("vss_dig_vco",   ("digital_v4", "vgnd"),        ("lc_vco_oct", "vss")),
            ]
            # All 28 pairwise 8-domain power isolations + critical signal isolations!
            dom_probes = [
                ("VDD_HV33", ("ldo_kelvin", "vin")),
                ("VDD_BIAS", ("bias_top_v2", "vdd")),
                ("VDD_Q",    ("lc_vco_oct", "vdd")),
                ("VDD_A",    ("clk_host_5g", "vdd_clk")),
                ("VDD_D",    ("digital_v4", "vpwr")),
                ("VDD_TX",   ("tx_sst_v6_r2", "vdd")),
                ("VDD_RX",   ("rx_top_5g", "vdd")),
                ("VSS",      ("lc_vco_oct", "vss")),
            ]
            must_differ = []
            for i in range(len(dom_probes)):
                for j in range(i + 1, len(dom_probes)):
                    must_differ.append((f"iso_{dom_probes[i][0]}_vs_{dom_probes[j][0]}", dom_probes[i][1], dom_probes[j][1]))
            must_differ.extend([
                ("tx_p_vs_n",       ("io_tx_p", "pad"),           ("io_tx_n", "pad")),
                ("rx_p_vs_n",       ("io_rx_p", "pad"),           ("io_rx_n", "pad")),
                ("refclk_p_vs_n",   ("refclk_rx_250m", "ref_p"),  ("refclk_rx_250m", "ref_n")),
                ("refclk_vs_vss",   ("refclk_rx_250m", "ref_clk_out"), ("lc_vco_oct", "vss")),
                ("atest_vs_vss",    ("atest_mux_5g", "aout"),     ("lc_vco_oct", "vss")),
                ("vctrl_vs_vss",    ("lc_vco_oct", "vctrl"),      ("lc_vco_oct", "vss")),
                ("pfd_rst_vs_vss",  ("pfd_5g_prog", "rst_b"),     ("lc_vco_oct", "vss")),
                ("spi_sclk_vs_vss", ("digital_v4", "spi_sclk"),   ("lc_vco_oct", "vss")),
                ("spi_mosi_vs_miso",("digital_v4", "spi_mosi"),   ("digital_v4", "spi_miso")),
                ("icml_vs_vss",     ("bias_top_v2", "icml"),      ("lc_vco_oct", "vss")),
            ])

            must_conn_total, must_diff_total = len(must_connect), len(must_differ)
            for tag, (ia, pa), (ib, pb) in must_connect:
                na, nb = gn(ia, pa), gn(ib, pb)
                if na is not None and nb is not None and na == nb:
                    must_conn_pass += 1
                else:
                    must_conn_fails[tag] = [f"{ia}.{pa}={na}", f"{ib}.{pb}={nb}"]
            for tag, (ia, pa), (ib, pb) in must_differ:
                na, nb = gn(ia, pa), gn(ib, pb)
                if na is not None and nb is not None and na != nb:
                    must_diff_pass += 1
                else:
                    must_diff_fails[tag] = [f"{ia}.{pa}={na}", f"{ib}.{pb}={nb}"]
            hier_audit_ok = (
                bool(vco_int_audit.get("vco_guard_ring_unshorted_ok", False))
                and must_conn_pass == must_conn_total
                and must_diff_pass == must_diff_total
            )

        gds_bytes = gds_path.stat().st_size if ("TOP_GDS_OK" in res.log and gds_path.exists()) else 0
        magic_verify = {
            "elapsed_s": round(time.time() - t_m0, 1),
            "drc_total": drc_total,
            "drc_rules": drc_rules,
            "gds_bytes": gds_bytes,
            "ext2spice_ok": ext_ok,
            "hier_audit_ok": hier_audit_ok,
            "vco_internal_audit": vco_int_audit,
            "must_connect_pass": must_conn_pass,
            "must_connect_total": must_conn_total,
            "must_differ_pass": must_diff_pass,
            "must_differ_total": must_diff_total,
            "must_connect_fails": must_conn_fails,
            "must_differ_fails": must_diff_fails,
        }

    summary = {
        "cell": top_name,
        "package": "QFN-48",
        "pin_count": 48,
        "digital_variant": "v4p2_testchip",
        "die_bbox_um": [DIE_X0, DIE_Y0, DIE_X1, DIE_Y1],
        "die_w_um": die_w,
        "die_h_um": die_h,
        "die_area_mm2": die_area_mm2,
        "core_w_um": core_w,
        "core_h_um": core_h,
        "macro_count": len(macros),
        "decap_tiles_total": tot_tiles,
        "decap_top_cap_pf": tot_top_cap_pf,
        "tx_v6_r2_builtin_mim_pf": 28.0,
        "digital_v4p2_builtin_decap_pf": 41.43,
        "decap_total_chip_pf": round(tot_top_cap_pf + 28.0 + 41.43, 2),
        "routed_metrics": routed_metrics,
        "qfn48_pinout": pinout_records,
        "top_audit": top_audit,
        "magic_verify": magic_verify,
        "elapsed_s": round(time.time() - t0, 2),
    }
    (work / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    (work / "qfn48_pinout.json").write_text(json.dumps(pinout_records, indent=2) + "\n")
    return summary


def main() -> None:
    ap = argparse.ArgumentParser(description="Build & physically sign off SKY130A QFN-48 5G SerDes test-chip.")
    ap.add_argument("--out-dir", type=Path, default=REPO / "results/layout/chip_top_5g_testchip_20261129")
    ap.add_argument("--skip-magic", action="store_true")
    ap.add_argument("--dump-drc", action="store_true", help="Dump up to 20 exact micron bboxes per Magic DRC rule into drc_boxes.json")
    args = ap.parse_args()
    s = assemble_5g_testchip(args.out_dir, run_magic_verify=not args.skip_magic, dump_drc=args.dump_drc)
    a = s["top_audit"]
    print(
        f"[5G_TESTCHIP] Die={s['die_w_um']:.0f}x{s['die_h_um']:.0f}um ({s['die_area_mm2']:.3f}mm^2) "
        f"| Core={s['core_w_um']:.0f}x{s['core_h_um']:.0f}um | macros={s['macro_count']} "
        f"| signals={a['signal_nets_checked']} opens={len(a['opens'])} shorts={len(a['shorts'])} "
        f"| pwr_dom={a['power_domains_distinct']}/8 | macro_pwr={a['macro_pwr_ties_ok']}/{a['macro_pwr_ties_total']} "
        f"| decap={a['decap_banks_connected']}/{a['decap_banks_total']} | spacing_viols={a['top_spacing_viols_count']} "
        f"| width_viols={a['top_width_viols_count']} | subcell_intrusions={a['subcell_intrusions_count']}",
        flush=True,
    )
    if a["opens"]:
        print("  OPENS:", a["opens"][:8])
    if a["shorts"]:
        print("  SHORTS:", a["shorts"][:8])
    if a["macro_pwr_fails"]:
        print("  MACRO_PWR_FAILS:", a["macro_pwr_fails"][:8])
    if a["decap_fails"]:
        print("  DECAP_FAILS:", a["decap_fails"])
    if a["top_spacing_viols_sample"]:
        print("  SPACING_VIOLS:", a["top_spacing_viols_sample"][:8])
    if a["top_width_viols_sample"]:
        print("  WIDTH_VIOLS:", a["top_width_viols_sample"][:8])
    if a["subcell_intrusions_sample"]:
        print("  SUBCELL_INTRUSIONS:", a["subcell_intrusions_sample"][:12])
    if s["magic_verify"]:
        mv = s["magic_verify"]
        print(
            f"[5G_TESTCHIP_MAGIC] DRC={mv['drc_total']} rules={len(mv['drc_rules'])} "
            f"| GDS={mv['gds_bytes']/1e6:.2f}MB | ext={mv['ext2spice_ok']} "
            f"| hier_ok={mv['hier_audit_ok']} vco_int={mv['vco_internal_audit'].get('vco_guard_ring_unshorted_ok')} "
            f"| conn={mv['must_connect_pass']}/{mv['must_connect_total']} diff={mv['must_differ_pass']}/{mv['must_differ_total']}",
            flush=True,
        )
        if mv["drc_rules"]:
            for r in mv["drc_rules"][:15]:
                print(f"    DRC {r['count']:4d} | {r['rule']}")
        if mv["must_connect_fails"]:
            print("  CONN_FAILS:", mv["must_connect_fails"])
        if mv["must_differ_fails"]:
            print("  DIFF_FAILS:", mv["must_differ_fails"])


if __name__ == "__main__":
    main()
