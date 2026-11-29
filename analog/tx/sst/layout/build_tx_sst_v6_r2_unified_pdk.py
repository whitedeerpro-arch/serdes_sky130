#!/usr/bin/env python3
"""Unified SKY130A PDK Physical Layout Builder & Signoff Suite for TX v6 R2
(Compact Y-Compressed Core + Distributed 6x1 Slim-Strip VDRV LDO).

Welds the two independently signed-off R2 building blocks into 100% rectangular,
zero-dead-zone unified production macros matching the exact 30-port driver and
41-port 16:1 top schematics (`serdes_tx_sst_driver_5g_v6` / `serdes_tx_sst_top_5g_v6`):
  1. `serdes_tx_sst_driver_v6_r2_pdk` (~273.4 x 210.3 um, 30/30 ports)
  2. `serdes_tx_sst_top_v6_r2_pdk`    (~273.4 x 265.8 um = 72,665 um^2, -29.0% area &
                                       -127.6 um chip-top height vs v6_pdk 401.0 x 255.4 um!, 41/41 ports)

Strictly isolated under `analog/tx/sst/layout/variants/v6_r2_pdk/` and
`results/layout/tx_sst_v6_r2_pdk/unified/`. Never modifies frozen v4/v5/v6 files!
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
    grid,
    via4_array,
)
import build_tx_sst_v4_pdk as v4b  # noqa: E402
import build_tx_sst_v6_pdk as v6b  # noqa: E402
import build_tx_sst_v6_r2_pdk as r2c  # noqa: E402
import build_sst_vdrv_ldo_v6_strip_pdk as r2l  # noqa: E402

VARIANT_DIR = HERE / "variants" / "v6_r2_pdk"
RESULTS_DIR = slc.REPO / "results" / "layout" / "tx_sst_v6_r2_pdk" / "unified"


def _weld_strip_ldo_onto_core(
    c: Cell,
    core_meta: dict,
    ldo_cell: Cell,
    ldo_meta: dict,
) -> dict:
    """Weld `sst_vdrv_ldo_v6_strip_pdk` cleanly onto the flat North seam of `v6_core`."""
    # Place LDO strip at dx=1.0, dy=163.5 -> x in [1.0..263.0], y in [163.5..209.5]:
    #   - 2.20 um vertical M5 gap above core vdd_west top (161.3) for vdrv M5 bridge (y=163.5..165.9)
    #   - 2.00 um horizontal M5 gap between LDO SE vdd pad (x<=263.0) and core vss_east (x=265.0..267.4)
    #   - 2.00 um horizontal M5 gap between core vss_east (x<=267.4) and core vdd_east (x=269.4..271.8)
    dx_ldo = 1.000
    dy_ldo = 163.500
    c.include(ldo_cell, dx=dx_ldo, dy=dy_ldo)

    y_seam_core = core_meta["y_north_edge"]      # 161.300
    x_vdrv_sp   = core_meta["x_vdrv_sp"]         # 1.500
    x_vss_m5_e  = core_meta["x_vss_m5_e"]        # 266.200
    x_vdd_m5_e  = core_meta["x_vdd_m5_e"]        # 270.600
    x_sw1_w     = core_meta["x_sw1_w"]           # 0.600
    x_pad_out   = core_meta["x_pad_out"]         # 273.200

    # 1. VDRV M5 stitch: core vdrv_west (x=0.4..2.6, y_top=161.3) -> North to 165.9 -> East into LDO South vdrv bus (x=13..241, y=163.5..165.9)
    #    Also extend flush to West edge x=0.0 for clean West perimeter port!
    y_vdrv_lo = dy_ldo                           # 163.500
    y_vdrv_hi = grid(dy_ldo + 2.400)             # 165.900
    y_vdrv_c  = grid(dy_ldo + 1.200)             # 164.700
    c.rect("metal5", grid(x_vdrv_sp - 1.100), y_seam_core, grid(x_vdrv_sp + 1.100), y_vdrv_hi)
    c.rect("metal5", 0.000, y_vdrv_lo, grid(dx_ldo + 15.000), y_vdrv_hi)

    # 2. VSS M5 stitch: core vss_east (x=265.0..267.4) straight North to LDO North M5 VSS bus (y=206.9..209.5)
    #    Extend LDO North M5 VSS bus flush to x=0.0 (West) and x=267.4 (East spine)!
    y_vss_n_c  = grid(dy_ldo + ldo_meta["y_vss_n"])  # 208.200
    y_vss_n_lo = grid(dy_ldo + 43.400)               # 206.900
    y_vss_n_hi = grid(dy_ldo + 46.000)               # 209.500
    c.rect("metal5", grid(x_vss_m5_e - 1.200), y_seam_core, grid(x_vss_m5_e + 1.200), y_vss_n_hi)
    c.rect("metal5", 0.000, y_vss_n_lo, grid(x_vss_m5_e + 1.200), y_vss_n_hi)

    # 3. VDD M4/M5 stitch: core vdd_east (x=269.4..271.8) straight North to y=175.5 + wide 8.6 um M4 underpass
    #    passing cleanly UNDER vss_east M5 (zero M4 in vss_east!) into LDO SE vdd pad (x=257.8..262.2, y=165.9..174.5)!
    #    Also export vdd M5 flush to East perimeter x_pad_out=273.2 (chip SOUTH edge directly over VDD_TX rail!).
    y_vdd_top = grid(dy_ldo + 12.000)                # 175.500
    c.rect("metal5", grid(x_vdd_m5_e - 1.200), y_seam_core, grid(x_vdd_m5_e + 1.200), y_vdd_top)
    c.rect("metal5", grid(x_vdd_m5_e - 1.200), grid(dy_ldo + 8.600), x_pad_out, grid(dy_ldo + 11.400))
    c.rect("metal4", grid(dx_ldo + 256.800), grid(dy_ldo + 2.400), grid(x_vdd_m5_e + 1.200), grid(dy_ldo + 11.000))
    for vy_off in (3.600, 6.700, 9.800):
        via4_array(c, x_vdd_m5_e, grid(dy_ldo + vy_off), nx=1, ny=1)

    # 4. sw1 & sw0 M3 stitch: core sw1 (0.60, 161.3) straight North on M3 to y=168.90 -> East to LDO sw1 (1.0, 168.90)
    #    and export both sw1 & sw0 flush to West perimeter x=0.0!
    _, _, ldo_sw1_y = ldo_meta["ports"]["sw1"]
    _, _, ldo_sw0_y = ldo_meta["ports"]["sw0"]
    y_sw1_w = grid(dy_ldo + ldo_sw1_y)               # 168.900
    y_sw0_w = grid(dy_ldo + ldo_sw0_y)               # 170.950
    c.rect("metal3", grid(x_sw1_w - 0.190), y_seam_core, grid(x_sw1_w + 0.190), grid(y_sw1_w + 0.180))
    c.rect("metal3", 0.000, grid(y_sw1_w - 0.180), grid(dx_ldo + 0.300), grid(y_sw1_w + 0.180))
    c.rect("metal3", 0.000, grid(y_sw0_w - 0.180), grid(dx_ldo + 0.300), grid(y_sw0_w + 0.180))

    # 5. vbg M2: LDO North perimeter port at (dx_ldo + 88.055, dy_ldo + 46.0)
    _, ldo_vbg_x, ldo_vbg_y = ldo_meta["ports"]["vbg"]
    x_vbg_w = grid(dx_ldo + ldo_vbg_x)
    y_vbg_w = grid(dy_ldo + ldo_vbg_y)

    return {
        "dx_ldo": dx_ldo,
        "dy_ldo": dy_ldo,
        "y_top_edge": y_vss_n_hi,
        "vbg":  ("metal2", x_vbg_w, y_vbg_w),
        "sw0":  ("metal3", 0.000, y_sw0_w),
        "sw1":  ("metal3", 0.000, y_sw1_w),
        "vdrv": ("metal5", 0.000, y_vdrv_c),
        "vdd":  ("metal5", x_pad_out, grid(dy_ldo + 10.000)),
        "vss":  ("metal5", 0.000, y_vss_n_c),
    }


def build_sst_driver_v6_r2(cache: PdkCache, add_ports: bool = True) -> tuple[Cell, dict]:
    """Build unified 30-port TX v6 R2 Line Driver (`serdes_tx_sst_driver_v6_r2_pdk`)."""
    c = Cell()
    drv_core, core_meta = r2c.build_sst_driver_v6_core(cache, add_ports=False)
    ldo_strip, ldo_meta = r2l.build_sst_vdrv_ldo_v6_strip(cache, add_ports=False)
    c.include(drv_core, dx=0.0, dy=0.0)
    weld = _weld_strip_ldo_onto_core(c, core_meta, ldo_strip, ldo_meta)

    port_locs = dict(core_meta["ports"])
    for k in ("vbg", "sw0", "sw1", "vdrv", "vdd", "vss"):
        port_locs[k] = weld[k]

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

    return c, {**core_meta, "weld": weld, "ports": port_locs}


def build_sst_top_v6_r2(cache: PdkCache, add_ports: bool = True) -> tuple[Cell, dict]:
    """Build unified 41-port TX v6 R2 16:1 Top (`serdes_tx_sst_top_v6_r2_pdk`)."""
    c = Cell()
    top_core, core_meta = r2c.build_sst_top_v6_core(cache, add_ports=False)
    ldo_strip, ldo_meta = r2l.build_sst_vdrv_ldo_v6_strip(cache, add_ports=False)
    c.include(top_core, dx=0.0, dy=0.0)
    weld = _weld_strip_ldo_onto_core(c, core_meta, ldo_strip, ldo_meta)

    port_locs = dict(core_meta["ports"])
    for k in ("vbg", "sw0", "sw1", "vdrv", "vdd", "vss"):
        port_locs[k] = weld[k]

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

    return c, {**core_meta, "weld": weld, "ports": port_locs}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--only", nargs="*", help="Subset of unified cells to build")
    ap.add_argument("--no-review", action="store_true")
    ap.add_argument("--skip-png", action="store_true")
    args = ap.parse_args()

    VARIANT_DIR.mkdir(parents=True, exist_ok=True)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    cache = PdkCache(RESULTS_DIR / "_pdk_cache")

    specs = [
        ("serdes_tx_sst_driver_v6_r2_pdk", "serdes_tx_sst_driver_5g_v6",
         lambda: build_sst_driver_v6_r2(cache, add_ports=True),
         ["pad_p", "pad_n", "vdrv", "vdd", "vss", "phi0", "sw0", "sw1", "tx_ei", "vbg"], 480),
        ("serdes_tx_sst_top_v6_r2_pdk", "serdes_tx_sst_top_5g_v6",
         lambda: build_sst_top_v6_r2(cache, add_ports=True),
         ["pad_p", "pad_n", "vdrv", "vdd", "vss", "phi0", "sw0", "sw1", "vbg", "clk500_out", "clk250_out"], 600),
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
        bb = cell.bbox()
        print(f"  Raw bbox: x=[{bb[0]:.3f}, {bb[2]:.3f}] (W={bb[2]-bb[0]:.3f}), y=[{bb[1]:.3f}, {bb[3]:.3f}] (H={bb[3]-bb[1]:.3f})", flush=True)
        cell.write(mag_path)
        expected_ports = v6b.generate_ref_spice_v6(src_subckt, cell_name, ref_path)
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
            "source_subckt": src_subckt,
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
            "ports": {k: [v[0], round(v[1], 3), round(v[2], 3)] for k, v in meta["ports"].items()},
        }
        print(
            f"  RESULT {cell_name}: {w_um:.2f}x{h_um:.2f}um ({w_um*h_um:,.1f}um^2) | "
            f"DRC={chk['drc_total']} FP={fp} LVS={lvs_match} prop_err={lvs_prop_err} | "
            f"ports={len(rev['ports'])}/{len(expected_ports)} phys={rev['physical_passed']} rc_ok={summary[cell_name]['rc_devices_preserved']}",
            flush=True,
        )

    if not args.no_review and not args.only:
        out_json = VARIANT_DIR / "unified_r2_summary.json"
        out_json.write_text(json.dumps({"variant": "v6_r2_pdk", "pdk": "sky130A", "cells": summary}, indent=2) + "\n")
        print(f"\nWrote {out_json}", flush=True)


if __name__ == "__main__":
    main()
