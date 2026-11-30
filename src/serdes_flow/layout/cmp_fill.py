"""Automated SKY130A CMP density audit, foundry waffle-fill & antenna checker.

Separates the two physical levels of dummy insertion cleanly:
  1. Device-level matched dummies (`plan_matched_dummy_array`): dummy poly /
     dummy fingers flanking matched analog diff-pairs, mirrors, and resistors
     (generated parametrically inside Python macro builders for LDE/WPE/LOD).
  2. Chip-level foundry CMP density fill (`run_density_check`,
     `run_foundry_waffle_fill`, `run_antenna_check`): drives Magic with official
     `sky130A-GDS.tech` (`cif ostyle wafflefill(tiled)` and `cif ostyle density`)
     via `serdes_flow.layout.runner.run_magic` (`config/pdk.toml`, `stdin=DEVNULL`),
     avoiding upstream `generate_fill.py`/`check_density.py` `orig_clock`/`msgcat`
     crashes and `sky130B` env bugs, while strictly respecting `fillblock` keepouts.

CLI usage:
  uv run python -m serdes_flow.layout.cmp_fill density <path/to/top.gds|mag> --out-dir <dir>
  uv run python -m serdes_flow.layout.cmp_fill fill    <path/to/top.gds>     --out-dir <dir>
  uv run python -m serdes_flow.layout.cmp_fill antenna <path/to/cell.mag>    --out-dir <dir>
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

from .pdk import load_layout_tools, load_pdk_config
from .runner import RunResult, run_magic, write_receipt

# Official SkyWater SKY130A sliding-window (700x700 um) / whole-chip CMP density bounds
SKY130_DENSITY_BOUNDS_PCT: dict[str, tuple[float, float]] = {
    "FOM": (33.0, 57.0),
    "POLY": (15.0, 70.0),
    "LI1": (35.0, 60.0),
    "MET1": (35.0, 60.0),
    "MET2": (35.0, 60.0),
    "MET3": (35.0, 60.0),
    "MET4": (35.0, 60.0),
    "MET5": (45.0, 76.0),
}


def plan_matched_dummy_array(
    n_active_per_side: int,
    n_dummy_outer: int = 1,
    pattern: str = "ABBA",
) -> list[str]:
    """Generate a symmetric 1D matched device/finger sequence with outer dummy fingers."""
    if n_active_per_side < 1:
        raise ValueError("n_active_per_side must be >= 1")
    if n_dummy_outer < 0:
        raise ValueError("n_dummy_outer must be >= 0")

    pat = pattern.upper()
    if pat == "ABBA":
        if n_active_per_side % 2 == 0:
            core = ["A", "B", "B", "A"] * (n_active_per_side // 2)
        else:
            core = ["A", "B"] * (n_active_per_side // 2) + ["A", "B"] + ["B", "A"] * (n_active_per_side // 2)
    elif pat == "ABAB":
        core = ["A", "B"] * n_active_per_side
    elif pat == "AABB":
        core = ["A"] * n_active_per_side + ["B"] * n_active_per_side
    else:
        raise ValueError(f"Unsupported matching pattern: {pattern!r} (expected ABBA, ABAB, or AABB)")

    dummies = ["D"] * n_dummy_outer
    return dummies + core + dummies


def build_fillblock_overlay_tcl(
    top_cell: str,
    keepout_boxes_um: list[tuple[float, float, float, float]],
    layer: str = "fillblock",
    out_gds: Path | None = None,
) -> str:
    """Build a Magic Tcl snippet that paints `fillblock` keepouts over sensitive RF/analog zones."""
    lines = [
        "drc off",
        "crashbackups stop",
        f"load {top_cell}",
        "select top cell",
        "expand",
    ]
    for x1, y1, x2, y2 in keepout_boxes_um:
        lines.append(f"box {x1:.4f}um {y1:.4f}um {x2:.4f}um {y2:.4f}um")
        lines.append(f"paint {layer}")
    lines.append("save")
    if out_gds is not None:
        lines.append(f"gds write {Path(out_gds).resolve()}")
    lines.append("quit -noprompt")
    return "\n".join(lines) + "\n"


def build_density_check_tcl(layout_file: str, top_cell: str, is_gds: bool = True, step_um: float = 70.0) -> str:
    """Build a `msgcat`-free Magic Tcl script using official `sky130A-GDS.tech` `cif ostyle density`."""
    read_lines = (
        ["gds readonly true", "gds rescale false", f"gds read {layout_file}"] if is_gds else []
    )
    return "\n".join(
        [
            "drc off",
            "crashbackups stop",
            "locking disable",
            "tech unlock *",
            "units internal",
            "scalegrid 1 2",
            *read_lines,
            f"load {top_cell}",
            "select top cell",
            "expand",
            "box values 0 0 0 0",
            f"box size {step_um:.1f}um {step_um:.1f}um",
            "set stepbox [box values]",
            "set stepsizex [lindex $stepbox 2]",
            "set stepsizey [lindex $stepbox 3]",
            "select top cell",
            "set fullbox [property FIXED_BBOX]",
            'if {$fullbox == ""} { set fullbox [box values] }',
            "set xmin [lindex $fullbox 0]",
            "set ymin [lindex $fullbox 1]",
            "set xmax [lindex $fullbox 2]",
            "set ymax [lindex $fullbox 3]",
            "set fullwidth [expr {$xmax - $xmin}]",
            "set fullheight [expr {$ymax - $ymin}]",
            "set xtiles [expr {int(ceil(($fullwidth + 0.0) / $stepsizex))}]",
            "set ytiles [expr {int(ceil(($fullheight + 0.0) / $stepsizey))}]",
            'puts "XTILES=$xtiles"',
            'puts "YTILES=$ytiles"',
            "set xfrac [expr {1.0 - ($xtiles * $stepsizex - $fullwidth + 0.0) / $stepsizex}]",
            "set yfrac [expr {1.0 - ($ytiles * $stepsizey - $fullheight + 0.0) / $stepsizey}]",
            "if {$xfrac <= 0.0} {set xfrac 1.0}",
            "if {$yfrac <= 0.0} {set yfrac 1.0}",
            'puts "XFRAC=$xfrac"',
            'puts "YFRAC=$yfrac"',
            "cif ostyle density",
            "for {set y 0} {$y < $ytiles} {incr y} {",
            "    for {set x 0} {$x < $xtiles} {incr x} {",
            "        set xlo [expr {$xmin + $x * $stepsizex}]",
            "        set ylo [expr {$ymin + $y * $stepsizey}]",
            "        set xhi [expr {$xlo + $stepsizex}]",
            "        set yhi [expr {$ylo + $stepsizey}]",
            "        if {$xhi > $xmax} {set xhi $xmax}",
            "        if {$yhi > $ymax} {set yhi $ymax}",
            "        box values $xlo $ylo $xhi $yhi",
            "        flatten -dobbox -nolabels _dens_tile",
            "        load _dens_tile",
            "        select top cell",
            "        set fd [cif list cover fom_all]",
            "        set pd [cif list cover poly_all]",
            "        set ld [cif list cover li_all]",
            "        set m1 [cif list cover m1_all]",
            "        set m2 [cif list cover m2_all]",
            "        set m3 [cif list cover m3_all]",
            "        set m4 [cif list cover m4_all]",
            "        set m5 [cif list cover m5_all]",
            '        puts "TILE=$x,$y FOM=$fd POLY=$pd LI1=$ld MET1=$m1 MET2=$m2 MET3=$m3 MET4=$m4 MET5=$m5"',
            f"        load {top_cell}",
            "        cellname delete _dens_tile",
            "    }",
            "}",
            "quit -noprompt",
            "",
        ]
    )


def build_waffle_fill_tcl(
    gds_file: str,
    top_cell: str,
    out_fill_gds: str,
    tile_um: float = 700.0,
    merge_in_magic: bool = True,
) -> str:
    """Build a `msgcat`-free Magic Tcl script using official `cif ostyle wafflefill(tiled)`."""
    return "\n".join(
        [
            "drc off",
            "crashbackups stop",
            "locking disable",
            "tech unlock *",
            "units internal",
            "scalegrid 1 2",
            "box values 0 0 0 0",
            f"box size {tile_um:.1f}um {tile_um:.1f}um",
            "set stepbox [box values]",
            "set stepwidth [lindex $stepbox 2]",
            "set stepheight [lindex $stepbox 3]",
            "gds rescale false",
            "gds drccheck no",
            f"gds read {gds_file}",
            f"load {top_cell} -dereference",
            "select top cell",
            "expand",
            "cif ostyle wafflefill(tiled)",
            "select top cell",
            "set fullbox [property FIXED_BBOX]",
            'if {$fullbox == ""} { set fullbox [box values] }',
            "set xmin [lindex $fullbox 0]",
            "set ymin [lindex $fullbox 1]",
            "set xmax [lindex $fullbox 2]",
            "set ymax [lindex $fullbox 3]",
            "set fullwidth [expr {$xmax - $xmin}]",
            "set fullheight [expr {$ymax - $ymin}]",
            "set xtiles [expr {int(ceil(($fullwidth + 0.0) / $stepwidth))}]",
            "set ytiles [expr {int(ceil(($fullheight + 0.0) / $stepheight))}]",
            'puts "FILL_TILES=${xtiles}x${ytiles}"',
            "for {set y 0} {$y < $ytiles} {incr y} {",
            "    for {set x 0} {$x < $xtiles} {incr x} {",
            "        set xlo [expr {$xmin + $x * $stepwidth}]",
            "        set ylo [expr {$ymin + $y * $stepheight}]",
            "        set xhi [expr {$xlo + $stepwidth}]",
            "        set yhi [expr {$ylo + $stepheight}]",
            "        if {$xhi > $xmax} {set xhi $xmax}",
            "        if {$yhi > $ymax} {set yhi $ymax}",
            "        box values $xlo $ylo $xhi $yhi",
            "        box grow c 1.6um",
            f"        flatten -dobox -nolabels {top_cell}_fill_${{x}}_${{y}}",
            f"        load {top_cell}_fill_${{x}}_${{y}}",
            '        property GDS_FILE ""',
            "        select top cell",
            "        erase COMMENT",
            "        box values $xlo $ylo $xhi $yhi",
            "        paint COMMENT",
            f"        gds write {top_cell}_fill_${{x}}_${{y}}.gds",
            f"        load {top_cell}",
            f"        cellname delete {top_cell}_fill_${{x}}_${{y}}",
            "    }",
            "}",
            "cif ostyle sky130()",
            "gds readonly false",
            "gds rescale false",
            "for {set y 0} {$y < $ytiles} {incr y} {",
            "    for {set x 0} {$x < $xtiles} {incr x} {",
            f"        gds read {top_cell}_fill_${{x}}_${{y}}.gds",
            f"        load {top_cell}_fill_pattern -silent",
            "        box values 0 0 0 0",
            f"        getcell {top_cell}_fill_${{x}}_${{y}} child 0 0",
            "    }",
            "}",
            f"load {top_cell}_fill_pattern -silent",
            f"gds write {out_fill_gds}",
            *(
                [
                    f"load {top_cell}",
                    "box values 0 0 0 0",
                    f"getcell {top_cell}_fill_pattern child 0 0",
                    f"gds write {top_cell}_filled.gds",
                ]
                if merge_in_magic
                else []
            ),
            'puts "FILL_DONE=1"',
            "quit -noprompt",
            "",
        ]
    )


def merge_fill_gds_klayout(
    orig_gds: Path,
    fill_gds: Path,
    out_filled_gds: Path,
    timeout: int = 300,
) -> bool:
    """Hierarchically merge `fill_gds` into `orig_gds` via KLayout (~3-5 s for 300+ MB)."""
    tools = load_layout_tools()
    if tools.klayout is None:
        return False
    script = (
        "import pya\n"
        f"ly = pya.Layout(); ly.read({str(orig_gds)!r})\n"
        "top = ly.top_cell()\n"
        f"lf = pya.Layout(); lf.read({str(fill_gds)!r})\n"
        "ft = lf.top_cell()\n"
        "fc = ly.create_cell(ft.name)\n"
        "fc.copy_tree(ft)\n"
        "top.insert(pya.CellInstArray(fc.cell_index(), pya.Trans(0, 0)))\n"
        f"ly.write({str(out_filled_gds)!r})\n"
    )
    with tempfile.NamedTemporaryFile(suffix=".py", mode="w", delete=False) as tf:
        tf.write(script)
        script_path = Path(tf.name)
    try:
        proc = subprocess.run(
            [str(tools.klayout), "-b", "-r", str(script_path)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode == 0 and out_filled_gds.is_file() and out_filled_gds.stat().st_size > 0
    finally:
        script_path.unlink(missing_ok=True)


def parse_density_output(log_text: str) -> dict:
    """Parse structured `TILE=` density lines (or legacy `check_density.py` stdout)."""
    xtiles = ytiles = 0
    xfrac = yfrac = 1.0
    tiles: dict[tuple[int, int], dict[str, float]] = {}
    legacy_global: dict[str, float] = {}
    legacy_errors: list[str] = []
    in_legacy_global = False

    for raw in log_text.splitlines():
        line = raw.strip()
        if line.startswith("XTILES="):
            xtiles = int(line.split("=", 1)[1])
        elif line.startswith("YTILES="):
            ytiles = int(line.split("=", 1)[1])
        elif line.startswith("XFRAC="):
            xfrac = float(line.split("=", 1)[1])
        elif line.startswith("YFRAC="):
            yfrac = float(line.split("=", 1)[1])
        elif line.startswith("TILE="):
            toks = line.split()
            xy = toks[0].split("=", 1)[1].split(",")
            tx, ty = int(xy[0]), int(xy[1])
            vals: dict[str, float] = {}
            for tok in toks[1:]:
                if "=" in tok:
                    k, v = tok.split("=", 1)
                    try:
                        vals[k] = float(v)
                    except ValueError:
                        pass
            tiles[(tx, ty)] = vals
        elif "Whole-chip (global) density results:" in line:
            in_legacy_global = True
        elif line.startswith("***Error:"):
            legacy_errors.append(line.replace("***Error:", "").strip())
        elif in_legacy_global:
            m = re.match(r"^(FOM|POLY|LI1|MET[1-5])\s+Density:\s+([0-9.]+)", line)
            if m:
                legacy_global[m.group(1)] = round(float(m.group(2)) * 100.0, 2)

    global_pct: dict[str, float] = {}
    errors: list[str] = list(legacy_errors)
    if tiles:
        weights: dict[tuple[int, int], float] = {}
        for (tx, ty) in tiles:
            wx = xfrac if (xtiles > 0 and tx == xtiles - 1) else 1.0
            wy = yfrac if (ytiles > 0 and ty == ytiles - 1) else 1.0
            weights[(tx, ty)] = wx * wy
        wtot = sum(weights.values()) or 1.0
        for lyr in SKY130_DENSITY_BOUNDS_PCT:
            acc = sum(tiles[k].get(lyr, 0.0) * weights[k] for k in tiles)
            pct = round((acc / wtot) * 100.0, 2)
            global_pct[lyr] = pct
            lo, hi = SKY130_DENSITY_BOUNDS_PCT[lyr]
            if pct < lo:
                errors.append(f"{lyr} global density {pct:.2f}% < {lo:.0f}%")
            elif pct > hi:
                errors.append(f"{lyr} global density {pct:.2f}% > {hi:.0f}%")
    else:
        global_pct = legacy_global

    layer_status: dict[str, dict] = {}
    for lyr, (lo, hi) in SKY130_DENSITY_BOUNDS_PCT.items():
        val = global_pct.get(lyr)
        layer_status[lyr] = {
            "global_pct": val,
            "min_pct": lo,
            "max_pct": hi,
            "in_range": (val is not None and lo <= val <= hi),
        }
    return {
        "tiles_evaluated": len(tiles),
        "global_density_pct": global_pct,
        "layer_status": layer_status,
        "error_count": len(errors),
        "errors": errors[:50],
        "density_pass": (len(errors) == 0 and bool(global_pct)),
    }


def run_density_check(
    layout_path: Path,
    out_dir: Path,
    top_cell: str | None = None,
    step_um: float = 70.0,
    timeout: int = 1800,
) -> dict:
    """Run SKY130A `cif ostyle density` audit in an isolated directory via `run_magic`."""
    layout_path = Path(layout_path).resolve()
    if not layout_path.is_file():
        raise FileNotFoundError(f"Missing layout file: {layout_path}")
    pdk = load_pdk_config()
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    staged = out_dir / layout_path.name
    if staged != layout_path:
        shutil.copy2(layout_path, staged)

    is_gds = layout_path.suffix.lower() in (".gds", ".gds2")
    cell = top_cell or layout_path.stem
    tcl_path = out_dir / f"{cell}_density.tcl"
    tcl_path.write_text(build_density_check_tcl(staged.name, cell, is_gds=is_gds, step_um=step_um))

    res = run_magic(tcl_path, cwd=out_dir, timeout=timeout)
    (out_dir / "density_check.log").write_text(res.log)
    parsed = parse_density_output(res.log)
    report = {
        "tool": "sky130A_cif_density",
        "layout": str(layout_path),
        "cell": cell,
        "magic_ok": res.ok,
        "returncode": res.returncode,
        "elapsed_s": res.elapsed_s,
        **parsed,
    }
    write_receipt(out_dir / "density_summary.json", report, {"input": layout_path})
    return report


def run_foundry_waffle_fill(
    gds_path: Path,
    out_dir: Path,
    top_cell: str | None = None,
    tile_um: float = 700.0,
    test_only: bool = False,
    timeout: int = 3600,
) -> dict:
    """Generate official SKY130A wafflefill(tiled) dummy fill GDS via `run_magic`."""
    gds_path = Path(gds_path).resolve()
    if not gds_path.is_file():
        raise FileNotFoundError(f"Missing GDS file: {gds_path}")
    pdk = load_pdk_config()
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    staged = out_dir / gds_path.name
    if staged != gds_path:
        shutil.copy2(gds_path, staged)

    cell = top_cell or gds_path.stem
    fill_gds = out_dir / f"{cell}_fill_pattern.gds"
    filled_gds = out_dir / f"{cell}_filled.gds"
    tcl_path = out_dir / f"{cell}_waffle_fill.tcl"
    use_klayout_merge = load_layout_tools().klayout is not None
    tcl_path.write_text(
        build_waffle_fill_tcl(
            staged.name,
            cell,
            fill_gds.name,
            tile_um=tile_um,
            merge_in_magic=not use_klayout_merge,
        )
    )

    if test_only:
        report = {
            "tool": "sky130A_wafflefill",
            "input_gds": str(gds_path),
            "tcl_path": str(tcl_path),
            "fill_pattern_gds": None,
            "filled_gds": None,
            "test_only": True,
            "ok": True,
            "elapsed_s": 0.0,
        }
        write_receipt(out_dir / "fill_summary.json", report, {"input_gds": gds_path})
        return report

    t0 = time.monotonic()
    res = run_magic(tcl_path, cwd=out_dir, timeout=timeout, techfile=pdk.magic_gds_tech)
    merged_ok = False
    if res.ok and fill_gds.is_file() and fill_gds.stat().st_size > 0:
        if use_klayout_merge:
            merged_ok = merge_fill_gds_klayout(staged, fill_gds, filled_gds)
        else:
            merged_ok = filled_gds.is_file() and filled_gds.stat().st_size > 0
    elapsed = round(time.monotonic() - t0, 2)
    (out_dir / "generate_fill.log").write_text(res.log)
    ok = res.ok and fill_gds.is_file() and fill_gds.stat().st_size > 0 and merged_ok
    report = {
        "tool": "sky130A_wafflefill",
        "input_gds": str(gds_path),
        "cell": cell,
        "fill_pattern_gds": str(fill_gds) if fill_gds.is_file() else None,
        "fill_pattern_bytes": fill_gds.stat().st_size if fill_gds.is_file() else 0,
        "filled_gds": str(filled_gds) if filled_gds.is_file() else None,
        "filled_bytes": filled_gds.stat().st_size if filled_gds.is_file() else 0,
        "test_only": False,
        "magic_ok": res.ok,
        "returncode": res.returncode,
        "ok": ok,
        "elapsed_s": elapsed,
    }
    artifacts = {"input_gds": gds_path}
    if fill_gds.is_file():
        artifacts["fill_pattern_gds"] = fill_gds
    if filled_gds.is_file():
        artifacts["filled_gds"] = filled_gds
    write_receipt(out_dir / "fill_summary.json", report, artifacts)
    return report


def parse_antenna_log(log_text: str) -> dict:
    """Parse Magic `antennacheck` output into violation count & offending nets."""
    viols: list[str] = []
    for raw in log_text.splitlines():
        line = raw.strip()
        if "Antenna violation" in line or "ratio =" in line or "antennacheck:" in line.lower():
            if "0 antenna" not in line.lower():
                viols.append(line)
    m_tot = re.search(r"(\d+)\s+antenna\s+violation", log_text, re.IGNORECASE)
    total = int(m_tot.group(1)) if m_tot else len(viols)
    return {
        "antenna_violations": total,
        "samples": viols[:30],
        "antenna_pass": total == 0,
    }


def run_antenna_check(
    mag_path: Path,
    out_dir: Path,
    timeout: int = 1200,
) -> dict:
    """Run batch-safe Magic `extract all; antennacheck` via `serdes_flow.layout.runner`."""
    mag_path = Path(mag_path).resolve()
    if not mag_path.is_file():
        raise FileNotFoundError(f"Missing .mag file: {mag_path}")
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    tcl_path = out_dir / f"{mag_path.stem}_antenna.tcl"
    tcl_path.write_text(
        "\n".join(
            [
                "crashbackups stop",
                "drc off",
                "units internal",
                f"addpath {mag_path.parent}",
                f"load {mag_path.stem} -dereference",
                "select top cell",
                "expand",
                f"extract path {out_dir}",
                "extract do local",
                "extract no all",
                "extract all",
                "antennacheck",
                "quit -noprompt",
                "",
            ]
        )
    )
    res: RunResult = run_magic(tcl_path, cwd=out_dir, timeout=timeout)
    (out_dir / f"{mag_path.stem}_antenna.log").write_text(res.log)
    parsed = parse_antenna_log(res.log)
    report = {
        "tool": "magic_antennacheck",
        "cell": mag_path.stem,
        "mag_path": str(mag_path),
        "magic_ok": res.ok,
        "elapsed_s": res.elapsed_s,
        **parsed,
    }
    write_receipt(out_dir / f"{mag_path.stem}_antenna_summary.json", report, {"mag": mag_path})
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_dens = sub.add_parser("density", help="Run official SKY130A cif ostyle density audit")
    p_dens.add_argument("layout", type=Path)
    p_dens.add_argument("--out-dir", type=Path, required=True)
    p_dens.add_argument("--top-cell", type=str, default=None)
    p_dens.add_argument("--step-um", type=float, default=70.0)
    p_dens.add_argument("--timeout", type=int, default=1800)

    p_fill = sub.add_parser("fill", help="Generate official SKY130A wafflefill(tiled) dummy fill GDS")
    p_fill.add_argument("gds", type=Path)
    p_fill.add_argument("--out-dir", type=Path, required=True)
    p_fill.add_argument("--top-cell", type=str, default=None)
    p_fill.add_argument("--tile-um", type=float, default=700.0)
    p_fill.add_argument("--test-only", action="store_true", help="Generate Tcl script without executing Magic")
    p_fill.add_argument("--timeout", type=int, default=3600)

    p_ant = sub.add_parser("antenna", help="Run batch-safe Magic antenna rule check")
    p_ant.add_argument("mag", type=Path)
    p_ant.add_argument("--out-dir", type=Path, required=True)
    p_ant.add_argument("--timeout", type=int, default=1200)

    args = ap.parse_args(argv)
    if args.cmd == "density":
        rep = run_density_check(
            args.layout, args.out_dir, top_cell=args.top_cell, step_um=args.step_um, timeout=args.timeout
        )
        print(json.dumps(rep, indent=2))
        return 0 if rep["density_pass"] else 1
    if args.cmd == "fill":
        rep = run_foundry_waffle_fill(
            args.gds,
            args.out_dir,
            top_cell=args.top_cell,
            tile_um=args.tile_um,
            test_only=args.test_only,
            timeout=args.timeout,
        )
        print(json.dumps(rep, indent=2))
        return 0 if rep["ok"] else 1
    rep = run_antenna_check(args.mag, args.out_dir, timeout=args.timeout)
    print(json.dumps(rep, indent=2))
    return 0 if (rep["magic_ok"] and rep["antenna_pass"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
