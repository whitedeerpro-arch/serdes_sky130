#!/usr/bin/env python3
"""Reusable SKY130A layout pre-check & Magic DRC coordinate-dump toolkit.

Provides fast, seconds-scale geometric audits before launching long full-chip
Magic runs, plus a standardized Magic `drc(full)` coordinate dumper invoked
strictly through `magicutil.run_magic` (`config/pdk.toml`, `stdin=DEVNULL`).

CLI usage:
  uv run python verification/layout/precheck.py geom <path/to/cell.mag>
  uv run python verification/layout/precheck.py drc  <path/to/cell.mag> [--out drc_boxes.json]
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
import sys
import tempfile

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import magicutil as mu  # noqa: E402

SKY130_MIN_WIDTH_UM: dict[str, float] = {
    "metal1": 0.14,
    "metal2": 0.14,
    "metal3": 0.30,
    "metal4": 0.30,
    "metal5": 1.60,
}

# Same-layer via-cut minimum edge-to-edge spacing in SKY130A (um)
SKY130_MIN_VIA_SPACE_UM: dict[str, float] = {
    "via": 0.17,
    "via2": 0.20,
    "via3": 0.20,
    "via4": 0.42,
}

# Standard SKY130A Magic layer aliases for via cuts
VIA_LAYER_ALIASES: dict[str, str] = {
    "via1": "via",
    "m2contact": "via",
    "via2": "via2",
    "m3contact": "via2",
    "via3": "via3",
    "via4": "via4",
    "via": "via",
}


def parse_mag_rects_um(mag_path: Path) -> dict[str, list[tuple[float, float, float, float]]]:
    """Parse top-level `rect` shapes from a Magic `.mag` file into micron tuples."""
    text = Path(mag_path).read_text(errors="replace")
    scale_um = 0.01  # default magscale 1 1 => 10 nm per internal unit
    m_scale = re.search(r"^magscale\s+(\d+)\s+(\d+)\s*$", text, re.MULTILINE)
    if m_scale:
        num, den = int(m_scale.group(1)), int(m_scale.group(2))
        if den > 0:
            scale_um = 0.01 * (num / den)

    rects: dict[str, list[tuple[float, float, float, float]]] = defaultdict(list)
    cur_layer: str | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("<< ") and line.endswith(" >>"):
            cur_layer = line[3:-3].strip()
            if cur_layer in ("labels", "properties", "end", "checkpaint"):
                cur_layer = None
            continue
        if cur_layer and line.startswith("rect "):
            parts = line.split()
            if len(parts) == 5:
                x1, y1, x2, y2 = (int(v) * scale_um for v in parts[1:5])
                if x2 < x1:
                    x1, x2 = x2, x1
                if y2 < y1:
                    y1, y2 = y2, y1
                rects[cur_layer].append((x1, y1, x2, y2))
    return dict(rects)


METAL_PLANE_CONTACTS: dict[str, tuple[str, ...]] = {
    "metal1": ("metal1", "viali", "via1", "via", "m2contact"),
    "metal2": ("metal2", "via1", "via", "m2contact", "via2", "m3contact"),
    "metal3": ("metal3", "via2", "m3contact", "via3", "mimcap", "mimcapcontact"),
    "metal4": ("metal4", "via3", "via4", "mimcap", "mimcap2", "mimcapcontact", "mimcap2contact"),
    "metal5": ("metal5", "via4", "mimcap2", "mimcap2contact"),
}


def _abuts_any(
    box: tuple[float, float, float, float],
    idx: int,
    same_lyr: list[tuple[float, float, float, float]],
    other_boxes: list[tuple[float, float, float, float]],
    eps: float = 1e-4,
) -> bool:
    x1, y1, x2, y2 = box
    for j, (ox1, oy1, ox2, oy2) in enumerate(same_lyr):
        if j == idx:
            continue
        if x1 <= ox2 + eps and x2 >= ox1 - eps and y1 <= oy2 + eps and y2 >= oy1 - eps:
            return True
    for ox1, oy1, ox2, oy2 in other_boxes:
        if x1 <= ox2 + eps and x2 >= ox1 - eps and y1 <= oy2 + eps and y2 >= oy1 - eps:
            return True
    return False


def check_min_width(
    rects_um: dict[str, list[tuple[float, float, float, float]]],
    min_width_um: dict[str, float] | None = None,
    tol_um: float = 1e-3,
    max_samples: int = 50,
    ignore_abutting_tiles: bool = False,
) -> list[dict]:
    """Check top-level metal rectangles against SKY130A minimum width rules.

    Set `ignore_abutting_tiles=True` when auditing Magic-saved `.mag` files where
    Magic's corner-stitching splits via enclosure rims into narrow abutting tiles.
    """
    rules = SKY130_MIN_WIDTH_UM if min_width_um is None else min_width_um
    viols: list[dict] = []
    for lyr, mw in rules.items():
        same_lyr = rects_um.get(lyr, ())
        other_boxes: list[tuple[float, float, float, float]] = []
        if ignore_abutting_tiles:
            for clyr in METAL_PLANE_CONTACTS.get(lyr, ()):
                if clyr != lyr:
                    other_boxes.extend(rects_um.get(clyr, ()))
        for idx, (x1, y1, x2, y2) in enumerate(same_lyr):
            w = min(x2 - x1, y2 - y1)
            if w < mw - tol_um:
                if ignore_abutting_tiles and _abuts_any((x1, y1, x2, y2), idx, list(same_lyr), other_boxes):
                    continue
                viols.append(
                    {
                        "layer": lyr,
                        "width_um": round(w, 4),
                        "min_width_um": mw,
                        "box_um": [round(x1, 4), round(y1, 4), round(x2, 4), round(y2, 4)],
                    }
                )
                if len(viols) >= max_samples:
                    return viols
    return viols


def check_via_spacing(
    rects_um: dict[str, list[tuple[float, float, float, float]]],
    min_space_um: dict[str, float] | None = None,
    tol_um: float = 1e-3,
    max_samples: int = 50,
) -> list[dict]:
    """Detect overlapping or sub-min-spacing cuts on `via`/`via2`/`via3`/`via4`.

    Uses an X-sorted sweep line so thousands of chip-top vias check in < 0.2 s.
    """
    rules = SKY130_MIN_VIA_SPACE_UM if min_space_um is None else min_space_um
    grouped: dict[str, list[tuple[float, float, float, float]]] = defaultdict(list)
    for lyr, boxes in rects_um.items():
        canon = VIA_LAYER_ALIASES.get(lyr)
        if canon in rules:
            grouped[canon].extend(boxes)

    viols: list[dict] = []
    for lyr, ms in rules.items():
        # Magic corner-stitching deduplicates exact identical rectangles on load.
        boxes = sorted(set(grouped.get(lyr, ())), key=lambda b: (b[0], b[1]))
        n = len(boxes)
        for i in range(n):
            ax1, ay1, ax2, ay2 = boxes[i]
            x_limit = ax2 + ms - tol_um
            for j in range(i + 1, n):
                bx1, by1, bx2, by2 = boxes[j]
                if bx1 >= x_limit:
                    break
                dx = max(0.0, bx1 - ax2, ax1 - bx2)
                dy = max(0.0, by1 - ay2, ay1 - by2)
                if dx < ms - tol_um and dy < ms - tol_um:
                    gap = (dx * dx + dy * dy) ** 0.5
                    if gap < ms - tol_um:
                        kind = "partial_overlap" if gap <= tol_um else "sub_min_space"
                        viols.append(
                            {
                                "layer": lyr,
                                "kind": kind,
                                "gap_um": round(gap, 4),
                                "min_space_um": ms,
                                "box_a_um": [round(ax1, 4), round(ay1, 4), round(ax2, 4), round(ay2, 4)],
                                "box_b_um": [round(bx1, 4), round(by1, 4), round(bx2, 4), round(by2, 4)],
                            }
                        )
                        if len(viols) >= max_samples:
                            return viols
    return viols


def check_subcell_intrusions(
    signal_segments: list[dict],
    subcell_boxes: list[tuple[str, float, float, float, float]],
    inset_um: float = 0.35,
    own_pin_margin_um: float = 2.5,
    max_samples: int = 50,
) -> list[dict]:
    """Detect signal rectangles crossing inside child macro/decap/ESD interiors.

    Each entry in `signal_segments` has keys:
      `net` (str), `layer` (str), `box_um` ((x1, y1, x2, y2)),
      optional `own_pins` (list of (subcell_name, px, py)).
    """
    shrunk = [
        (name, sx1 + inset_um, sy1 + inset_um, sx2 - inset_um, sy2 - inset_um)
        for name, sx1, sy1, sx2, sy2 in subcell_boxes
        if (sx2 - sx1) > 2.0 * inset_um and (sy2 - sy1) > 2.0 * inset_um
    ]
    intrusions: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for seg in signal_segments:
        net = seg["net"]
        lyr = seg["layer"]
        x1, y1, x2, y2 = seg["box_um"]
        own_pins = seg.get("own_pins", ())
        for sname, sx1, sy1, sx2, sy2 in shrunk:
            if x2 <= sx1 or x1 >= sx2 or y2 <= sy1 or y1 >= sy2:
                continue
            ox1, oy1, ox2, oy2 = max(x1, sx1), max(y1, sy1), min(x2, sx2), min(y2, sy2)
            exempt = False
            for pinst, px, py in own_pins:
                if pinst == sname and (
                    ox1 >= px - own_pin_margin_um
                    and ox2 <= px + own_pin_margin_um
                    and oy1 >= py - own_pin_margin_um
                    and oy2 <= py + own_pin_margin_um
                ):
                    exempt = True
                    break
            if exempt:
                continue
            key = (net, lyr, sname)
            if key not in seen:
                seen.add(key)
                intrusions.append(
                    {
                        "net": net,
                        "layer": lyr,
                        "subcell": sname,
                        "overlap_um": [round(ox1, 3), round(oy1, 3), round(ox2, 3), round(oy2, 3)],
                    }
                )
                if len(intrusions) >= max_samples:
                    return intrusions
    return intrusions


def build_drc_dump_tcl(top_cell: str, limit_per_rule: int = 50, style: str = "drc(full)") -> str:
    """Return a batch-safe Magic Tcl script that runs full DRC and prints exact um boxes."""
    return "\n".join(
        [
            f"load {top_cell}",
            "select top cell",
            "expand",
            f"drc style {style}",
            "drc on",
            "drc euclidean on",
            "drc check",
            "drc catchup",
            "set ntot [drc count total]",
            'puts "DRC_TOTAL=$ntot"',
            "set why [drc listall why]",
            "set nrules 0",
            "foreach {rule boxes} $why {",
            "    incr nrules",
            '    puts "DRC_RULE=$rule"',
            "    set k 0",
            "    foreach b $boxes {",
            f"        if {{$k >= {int(limit_per_rule)}}} {{break}}",
            "        set x1 [expr {[lindex $b 0] * 0.005}]",
            "        set y1 [expr {[lindex $b 1] * 0.005}]",
            "        set x2 [expr {[lindex $b 2] * 0.005}]",
            "        set y2 [expr {[lindex $b 3] * 0.005}]",
            '        puts [format "DRC_BOX=%.4f %.4f %.4f %.4f" $x1 $y1 $x2 $y2]',
            "        incr k",
            "    }",
            "}",
            'puts "DRC_RULES_COUNT=$nrules"',
            "quit -noprompt",
            "",
        ]
    )


def parse_drc_dump_log(log_text: str) -> dict:
    """Parse structured `DRC_TOTAL` / `DRC_RULE` / `DRC_BOX` lines from Magic output."""
    drc_total: int | None = None
    rules: list[dict] = []
    cur: dict | None = None
    for raw in log_text.splitlines():
        line = raw.strip()
        if line.startswith("DRC_TOTAL="):
            try:
                drc_total = int(line.split("=", 1)[1].strip())
            except ValueError:
                pass
        elif line.startswith("DRC_RULE="):
            cur = {"rule": line.split("=", 1)[1].strip(), "boxes_um": []}
            rules.append(cur)
        elif line.startswith("DRC_BOX=") and cur is not None:
            parts = line.split("=", 1)[1].split()
            if len(parts) == 4:
                cur["boxes_um"].append([float(v) for v in parts])
    if drc_total is None:
        drc_total = sum(len(r["boxes_um"]) for r in rules)
    return {
        "drc_total": drc_total,
        "rule_count": len(rules),
        "rules": rules,
    }


def run_magic_drc_dump(
    mag_path: Path,
    out_json: Path | None = None,
    timeout: int = 900,
    limit_per_rule: int = 50,
) -> dict:
    """Run Magic `drc(full)` via `magicutil.run_magic` and optionally write `drc_boxes.json`."""
    mag_path = Path(mag_path).resolve()
    if not mag_path.is_file():
        raise FileNotFoundError(f"Missing .mag file: {mag_path}")
    top_cell = mag_path.stem
    tcl_text = build_drc_dump_tcl(top_cell, limit_per_rule=limit_per_rule)
    with tempfile.NamedTemporaryFile("w", suffix="_drc_dump.tcl", dir=mag_path.parent, delete=False) as tf:
        tcl_path = Path(tf.name)
        tf.write(tcl_text)
    try:
        res = mu.run_magic(tcl_path, cwd=mag_path.parent, timeout=timeout)
    finally:
        tcl_path.unlink(missing_ok=True)
    parsed = parse_drc_dump_log(res.log)
    parsed["cell"] = top_cell
    parsed["mag_path"] = str(mag_path)
    parsed["magic_ok"] = res.ok
    if out_json is not None:
        out_json = Path(out_json)
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json.dumps(parsed, indent=2) + "\n")
    return parsed


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_geom = sub.add_parser("geom", help="Run instant Python metal-width & via-spacing audit on a .mag file")
    p_geom.add_argument("mag", type=Path)

    p_drc = sub.add_parser("drc", help="Run Magic drc(full) via magicutil and dump per-rule um coordinates")
    p_drc.add_argument("mag", type=Path)
    p_drc.add_argument("--out", type=Path, default=None)
    p_drc.add_argument("--limit", type=int, default=50)
    p_drc.add_argument("--timeout", type=int, default=900)

    args = ap.parse_args(argv)
    if args.cmd == "geom":
        rects = parse_mag_rects_um(args.mag)
        w_v = check_min_width(rects, ignore_abutting_tiles=True)
        v_v = check_via_spacing(rects)
        summary = {
            "mag": str(args.mag),
            "layers_parsed": sorted(rects.keys()),
            "width_viols": len(w_v),
            "via_spacing_viols": len(v_v),
            "width_samples": w_v[:10],
            "via_spacing_samples": v_v[:10],
        }
        print(json.dumps(summary, indent=2))
        return 1 if (w_v or v_v) else 0

    report = run_magic_drc_dump(args.mag, out_json=args.out, timeout=args.timeout, limit_per_rule=args.limit)
    print(
        f"[precheck.drc] cell={report['cell']} magic_ok={report['magic_ok']} "
        f"drc_total={report['drc_total']} rules={report['rule_count']}"
    )
    if args.out:
        print(f"[precheck.drc] saved {args.out}")
    return 0 if (report["magic_ok"] and report["drc_total"] == 0) else 1


if __name__ == "__main__":
    raise SystemExit(main())
