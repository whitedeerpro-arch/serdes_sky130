#!/usr/bin/env python3
"""Backwards-compatible CLI facade for `serdes_flow.layout.precheck`.

CLI usage:
  uv run python verification/layout/precheck.py geom <path/to/cell.mag>
  uv run python verification/layout/precheck.py drc  <path/to/cell.mag> [--out drc_boxes.json]
"""
from __future__ import annotations

from serdes_flow.layout.precheck import (  # noqa: F401
    METAL_PLANE_CONTACTS,
    SKY130_MIN_VIA_SPACE_UM,
    SKY130_MIN_WIDTH_UM,
    VIA_LAYER_ALIASES,
    build_drc_dump_tcl,
    check_min_width,
    check_subcell_intrusions,
    check_via_spacing,
    main,
    parse_drc_dump_log,
    parse_mag_rects_um,
    run_magic_drc_dump,
)

if __name__ == "__main__":
    raise SystemExit(main())
