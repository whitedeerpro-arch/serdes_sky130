---
name: sky130-analog-layout
description: >-
  Use this skill when designing, refactoring, reviewing, or floorplanning any
  SKY130A analog, mixed-signal, RF, or chip-top physical layout macro in this
  repository. Enforces the 5-stage senior analog layout flow (intent -> port
  plan -> multi-budget Pareto floorplan -> topology-aware placement -> routing
  and quantitative quality gates) to prevent bloated whitespace, buried pins,
  and DRC-clean-but-poor-morphology layouts.
---

# SKY130A Five-Stage Analog & Chip-Top Layout Workflow

## Core Rules
1. **Generator-First (G2)**: Generate all layouts via parameterized Python builders using real SKY130A PDK primitives (`sky130::*_draw`); never hand-patch raw `.mag` polygons.
2. **Plan Before Drawing**: Complete Stages 1–3 before writing device coordinates or routing code.
3. **Anti-False-Pass Verification**: Never weaken verification scripts to pass. Require Magic `drc style drc(full)` + `drc catchup` (`drc_total == 0`), Netgen `Circuits match uniquely` with `prop_err == False` and `disconnected == []`, exact port order match, and independent hierarchical extraction proving power/ground/signal separation.
4. **Batch EDA Hygiene & Fast Pre-Check**: Always invoke Magic/Netgen through `verification/layout/magicutil.py` (`stdin=DEVNULL`, resolved script path, PDK root loaded from `config/pdk.toml`) — never run ad-hoc shell `magic` heredocs with unescaped `$var` (which can stall waiting on stdin). Use `verification/layout/precheck.py` (`geom` for instant min-width / `via4` spacing / subcell-intrusion checks; `drc --out drc_boxes.json` for exact per-rule coordinate dumps) before launching long full-chip Magic runs.
5. **SKY130A LDE Hygiene**: Standard Magic→ngspice extraction does not inject full BSIM4 LOD (`sa/sb`) or WPE (`sca/scb/scc`) parameters. Enforce matching constructively via uniform device orientation, outer dummy fingers/resistors, shared oversized N-wells (`>= 1.0 µm` active-to-well margin), and symmetric substrate taps (`<= 12 µm` max tap distance vs 15 µm rule).

## Stage 1 — Design Intent & Constraint Contract
Define an explicit intent summary (JSON or structured header dict) before geometry:
- **Signal flow**: primary axis (`W->E`, `S->N`) with zero unnecessary U-turns or feedback crossings.
- **Matching tiers**:
  - `DC_2D_CC` (comparators, bandgap, bias mirrors, resistor ladders): 2D common-centroid or 1D `ABBA` + outer dummies + guard rings.
  - `RF_1D_MIRROR` (5 GHz LC-VCO, 2.5 GHz CML, PI, slicers, SST): compact 1D mirror symmetry + shortest direct paths; **do not** over-fragment into 2D CC where cross-wire capacitance/skew degrades bandwidth.
- **Domains & EM keepouts**: quiet (`VDD_Q`) vs noisy (`VDD_A`/`VDD_D`) isolation moats; coil EM keepout (`>= 45 µm` M5/MIM, `>= 65 µm` sensitive `vctrl`/`LF`) and broken closed M5 eddy loops.
- **EM & Macro Budget**: target `(max_W, max_H)`, aspect-ratio range matching chip-top neighbors, `m5_allowed = false` (except inductor/chip-top power), and 50% derated SKY130A EM widths/via arrays (`met1/2: 2.8`, `met3/4: 6.8`, `met5: 10.17 mA/µm`, `mcon: 0.36`, `via1: 0.29 mA`).

## Stage 2 — Perimeter Port Plan & Flyline Pre-Check
- Derive each pin's target edge (`N/S/E/W`) from its actual neighbor macro on the chip top (use macro `MX`/`MY`/`R90` orientation deliberately to eliminate crossings).
- **Zero buried interior pins**: 100% of macro pins must land cleanly on the outer perimeter with unobstructed escape (never recessed behind an outer M3/M4 power rail!).
- **Ordered, roomy buses**: monotonic bit order (`b0..b3`, `lo0..lo3`, `hi0..hi3`) at `>= 1.0 µm` pitch (`>= 1.5–2.0 µm` preferred); shield sensitive differential clocks/inputs with `[VSS, P, N, VSS]`.
- Check bus crossings (`count_1d_crossings == 0`) and routing channel width (`>= N_tracks * pitch + 2 * margin`) before placing.

## Stage 3 — Multi-Budget Area & Aspect-Ratio Exploration
- Compute active/passive footprint and compare **>= 3 floorplan candidates** (e.g., low-profile horizontal strip vs compact square vs minimum weighted HPWL) before locking coordinates.
- For multi-block macros or chip-top assembly, score candidates programmatically on: `(W, H, Area, AR, Whitespace%, Weighted HPWL, Bus Crossings, EM Keepout Margin)`.
- Lock the Pareto winner that fits the parent slot cleanly (never stack 6 narrow rows vertically into a tall square with 45% whitespace!).

## Stage 4 — Topology-Aware Placement
- **Static CMOS / control rows**: apply dual-graph Euler-path transistor chaining to maximize S/D diffusion sharing, fold even fingers cleanly, and alternate flipped rows (`R0`/`MX`) to share continuous `VDD`/`VSS` tap rails.
- **Matched analog arrays**: place differential pairs/mirrors/resistor ladders first along the symmetry axis with dummies and low-R guard rings; fold long resistor ladders into compact multi-column serpentines matching target height.
- **Submacro integration**: verify parent-level guard rings or top buses never cross child macro rails on the same metal layer (use explicit higher-layer bridges + hierarchical extraction proof).

## Stage 5 — Routing Last & Quantitative Quality Gates
Route in strict priority order: (1) symmetric matched differential/high-speed nets, (2) wide multi-via power/ground trunks, (3) low-speed control/bias signals (track-packed cleanly).

Verify ALL hard gates before signoff:
1. `drc_total == 0` (Magic `drc(full)`) & `lvs_ok == True` (Netgen unique match, 0 prop errors, 0 disconnected, exact port list).
2. `m5_pct == 0.0` (standard analog/decap macros).
3. `perimeter_pin_pct == 100.0`, `blocked_escape_pins == 0`, `min_pin_pitch_um >= 1.0`, ordered bus `crossings == 0`.
4. Compactness: no dead-zone quadrant `> 20%` blank silicon; height/width within Stage-1 slot budget.
5. Matching & PEX: differential pair PEX `|dC|/C <= 2%`, matched via counts, `max_tap_dist_um <= 12.0`.
6. **Mandatory Visual Audit**: render PNG (and save user previews inside the workspace `results/preview_*/`, never hidden in `~/.gemini/`), inspect every PNG with `read_file` for whitespace, buried pins, label collisions, and awkward detours.
