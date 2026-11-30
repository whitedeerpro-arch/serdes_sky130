---
name: sky130-chip-top-signoff
description: >-
  Use this skill when assembling, padring-integrating, debugging DRC/LVS, or
  signing off a multi-domain SKY130A chip top (Magic drc(full), hierarchical
  ext2spice lvs connectivity/isolation audit, real-geometry 2D FVM static IR/EM,
  and silicon/wirebond rendering). Prevents Magic batch stdin hangs, DRC=0
  cross-domain shorts, padring/ESD clamp collisions, and misleading ideal-IR plots.
---

# SKY130A Multi-Domain Chip-Top Physical Signoff Runbook

## 1. Fast Pre-Check Before Long Magic Runs
Full-chip Magic `drc(full)` + GDSII + hierarchical extraction takes 6–15 minutes. Always catch trivial errors in < 1 second first:
1. Run `uv run python verification/layout/precheck.py geom <chip_top.mag>` (or call `check_min_width`, `check_via_spacing`, `check_subcell_intrusions` from `verification/layout/precheck.py`) to catch sub-minimum metal widths (`met3/4 < 0.30 µm`, `met5 < 1.60 µm`), overlapping/sub-spaced `via4` cuts (`< 0.42 µm`), and signal wires crossing inside child macros/decaps/ESD clamps.
2. Run the builder with `--skip-magic` to verify Python union-find connectivity (`opens == 0`, `shorts == 0`, `power_domains_distinct == 8`, all macro power ties and decap banks connected) before invoking Magic.

## 2. Batch-Safe Magic Invocation & DRC Coordinate Dump
- **Never** run ad-hoc shell `magic` heredocs with unescaped `$var` or attached stdin (can stall indefinitely). Always invoke Magic through [`verification/layout/magicutil.py`](../../../verification/layout/magicutil.py) (reads PDK from `config/pdk.toml`, validates script path, mounts `stdin=subprocess.DEVNULL`) and set `NotificationTimeoutSeconds`.
- To inspect exact failing `(rule, x1, y1, x2, y2)` micron boxes on any `.mag`:
  ```bash
  uv run python verification/layout/precheck.py drc <path/to/top.mag> --out drc_boxes.json
  ```
- **Hard DRC Gate**: `drc style drc(full)` + `drc euclidean on` + `drc catchup` must report **`drc_total == 0` (0 rules)**.

## 3. Padring, ESD Clamp & Core Ring Clearances (Proven SKY130A Rules)
1. **Pad Inner-Edge Keepouts**:
   - Top-level non-touching `metal5` collector buses must stop `>= 2.0 µm` inside pad inner edges to avoid `met5.2` violations against internal pad M5.
   - Top-level `via4` cuts must stay `>= 3.5 µm` clear of pad inner edges (pad internal `via4` extends to within `~1.3–1.7 µm` of the cell edge).
   - Horizontal `metal4` power jumpers near pad inner edges must stay `>= 1.2–2.5 µm` away from the pad boundary so they never graze an adjacent pad's internal M4 port.
2. **Active RC BigFET ESD Clamps (`serdes_5g_esd_clamp_1v8_pdk`)**:
   - `M5 = 0%` (safe to run wide M5 buses overhead), **but** active BigFET M4 fingers fill the clamp interior. Tie top-level M4 strictly on the outer port strips—never route M4 across the clamp interior.
3. **Inductor & EM Hygiene**:
   - Paint explicit `fillblock` keepouts over every on-chip inductor (LC-VCO coil, RX CTLE peaking spiral).
   - Break closed `metal5` VSS loops around the VCO coil with a `>= 20–50 µm` slit (see `sky130-rf-em-openems`).

## 4. Mandatory Strict Hierarchical `ext2spice lvs` Audit
`Magic DRC = 0` does **not** catch cross-domain shorts or child-cell interior shorts. Every chip-top signoff must run `extract all; ext2spice lvs` and verify an explicit non-`None` expectation table:
- **`must_connect`**: every macro power/ground pin, bondpad, decap bank, and key signal connects to its exact domain/net.
- **`must_differ`**: all 8 power domains (`VDD_HV33`, `VDD_BIAS`, `VDD_Q`, `VDD_A`, `VDD_D`, `VDD_TX`, `VDD_RX`, `VSS`), differential RF pairs (`TX_PAD_P/N`, `RX_IN_P/N`, `REFCLK_P/N`), sensitive analog nodes (`vctrl`, `fb250`, `icml`), and SPI pins extract as strictly distinct nets.
- **VCO Guard-Ring Internal Check**: explicitly assert `lc_vco_oct/Xact0` `vdd == VDD_Q != vss == ind0/sub`.

## 5. Real-Geometry 2D FVM Static IR/EM Signoff
- Model actual `.mag` polygons and `via4` cut arrays at Hot `100 °C` resistance and `110 °C` SKY130A DC EM limits (`analyze_chip_5g_testchip_ir_em.py` / `analyze_chip_5g_v3_ir_em.py`).
- Place Dirichlet voltage sources at real bondpad locations (and on-chip LDO output for `VDD_Q`), verify KCL current conservation, and require **8/8 domains IR PASS** and **8/8 domains EM PASS** (`metal < 100%`, `via < 100%`) on the **exact** `DRC = 0` `.mag` file.

## 6. Automated CMP Fill, Density & Antenna Signoff (`serdes_flow.layout.cmp_fill`)
- Do **not** invoke upstream `$PDK/libs.tech/magic/generate_fill.py` or `check_density.py` directly on this host (their Tcl `orig_clock format` crashes with `can't find package msgcat 1.6`, and `generate_fill.py` defaults to `sky130B`).
- Use the repo's batch-safe wrapper instead (honors `fillblock` keepouts over LC-VCO/CTLE inductors and T-Coils, reads `config/pdk.toml`, mounts `stdin=DEVNULL`):
  ```bash
  uv run python -m serdes_flow.layout.cmp_fill density <top.gds> --out-dir <dir>
  uv run python -m serdes_flow.layout.cmp_fill fill    <top.gds> --out-dir <dir>
  uv run python -m serdes_flow.layout.cmp_fill antenna <top.mag> --out-dir <dir>
  uv run python -m serdes_flow.layout.audit
  ```

## 7. Publication-Grade Visual Audit & Catalog Signoff
- Render dark & light full-chip silicon PNGs expanding all real macros (including 45° octagonal `tri` bondpad bevels) and—for packaged test-chips—a full wirebond diagram verifying **zero wirebond crossings**.
- Visually inspect **every** final PNG with `read_file` for label overlaps, clipped titles, or count mismatches against `summary.json`.
- Record `.mag`, `.gds`, and `_lvs.spice` SHA-256 digests in `results/catalog/<signoff>.json` and confirm `uv run pytest -q` + `repository_hygiene.py audit` + `0` stray EDA processes.
