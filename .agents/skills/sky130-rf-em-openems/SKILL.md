---
name: sky130-rf-em-openems
description: >-
  Use this skill when running 3D full-wave electromagnetic (EM) simulations of
  SKY130A on-chip inductors, VCO tanks, closed metal eddy-current loops, or
  victim trace mutual coupling using /usr/bin/openEMS on this host. Covers host
  tooling quirks, SKY130A BEOL stackup modeling, PEC topology pre-flight, mesh
  convergence, and verified chip-top EM keepout rules.
---

# SKY130A 3D Full-Wave EM Simulation with `openEMS`

## Host Tooling Constraints
- **Do NOT use `python3 -c "import openEMS"`**: broken on this host due to system `numpy`/`h5py` ABI mismatch.
- **Sanctioned working path**: generate CSXCAD XML directly from `uv run python` (see `verification/em/run_vco_5g_openems.py`) or via `/usr/bin/octave` (`addpath('/usr/share/octave/packages/openems-0.0.35')`), invoke `/usr/bin/openEMS sim.xml --numThreads=2`, and post-process port time-domain outputs in `uv run python`.
- **Do NOT use `xnec2c` / `nec2c`** for on-chip planar inductors: thin-wire free-space EFIE fails for wide planar spirals (`s < w`), lacks multilayer `SiO2`/`Si` stackup, and breaks down at deep-subwavelength `λ/6000` segments.
- **Resource & Disk Hygiene**: cap `--numThreads=2`, keep RAM `< 500 MB`, do NOT write multi-GB 3D field HDF5 dumps, and remove scratch dumps after saving compact port S/Z/L/Q/M JSON and plots.

## SKY130A Physical Modeling Checklist
1. **Stackup**: use exact `sky130A.tech` BEOL heights and finite sheet resistances via `ConductingSheet` (avoids CFL collapse from resolving thin vertical metal cells): `M5` (`1.26 µm`, `0.0285 Ω/sq`), `M4/M3` (`0.845 µm`, `0.047 Ω/sq`), `M2/M1` (`0.36 µm`, `0.125 Ω/sq`), `SiO2` ILD (`ε_r = 4.1`), lossy Si substrate (`10 Ω·cm`, `ε_r = 11.9`).
2. **PML-8 Stability**: inset lossy Si substrate away from PML-8 absorbing boundaries to guarantee late-time stability (`EndCriteria <= 1e-4`, verified energy decay `-34` to `-40 dB`).
3. **Mandatory PEC Topology Pre-Flight**: on 45° octagonal/diagonal coils, run `--debug-PEC` VTP export + Dijkstra shortest-path check between port terminals **before** full FDTD runs to guarantee zero staircased turn-to-turn shorts.
4. **Mesh Convergence Gate**: always compare coarse vs refined in-plane mesh (`e.g. 3.0 vs 2.5 µm`) on the isolated coil and confirm `ΔL <= 1%`, `ΔQ <= 2%`, and low-frequency `L(0.5 GHz)` matches analytical Neumann inductance.

## Proven SKY130A 5 GHz Octagonal Inductor Floorplan Rules
Verified by 10-scenario 3D FDTD (`results/em/vco_5g_openems_20261127/summary.json`):
1. **Break Closed M5 Eddy Loops**: a closed M5 VSS ring encircling the coil steals `-5.1%` `L(5 GHz)` (`+127 MHz` detuning) and `-7.6%` tank `R_p` (even at `65 µm`, a closed ring still steals `-3.5%` `L`). Cut a `>= 20 µm` slit (e.g., NW corner) to recover 100% of `L` and `Q` (`+5.4%` `Q`, `+11.2%` `R_p`).
2. **Keepout Knee**: with an open slit, `45 µm` edge-to-edge from outer coil metal is the exact convergence knee for heavy M5 bars and MIM arrays (`26 µm` still loses `-1.0 GHz` SRF).
3. **Sensitive Victim Separation**: keep `vctrl` / `LF` `>= 65 µm` from outer coil edge (`-74.3 dB`, `0.31 pH`) and relocate `fb250` outside the quiet VCO island (`>= 80 µm` or East bypass: `-23.1 dB` / `13.8×` lower mutual inductance).
4. **HS I/O Bridged T-Coil Verification**: for 5G I/O T-Coils (`M5` top spiral + stitched parallel `M4||M3` bottom spiral, `analog/io/hs_5g/`), verify `1.0 µm` mesh reciprocity (`|S12 - S21| ~ 0.00%`) and Neumann inductance match (`<= 1%`) before signing off ESD + pad S11.
