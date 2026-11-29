---
name: sky130-decap-pdn-audit
description: >-
  Use this skill when designing SKY130A decoupling capacitor tiles, strapping
  chip-top decap banks, or auditing multi-domain PDN AC impedance and transient
  droop. Prevents Magic extresist and BSIM4 quasi-static zero-ESR measurement
  blind spots, P+ guard-moat return bugs, and undamped high-Q LC anti-resonance.
---

# SKY130A Low-ESR Decap & True Distributed-RC PDN Audit

## Critical Measurement Blind Spots (Never Fall Into These!)
1. **Magic `extresist` Skips Passive Decap Nets**: Magic only traces `extresist` on nets driven by active FET drains/sources and extracts `0` resistors on passive MOS-gate/MIM/supply decap tiles.
2. **BSIM4 Default Hides MOS Channel/Gate ESR**: SKY130A `nfet_01v8` defaults to `nqsmod=0, rgatemod=0`, reporting `Re(Z) = 0.00 Ω` at 5 GHz.
3. **Required Extraction Method**:
   - Measure exact biased capacitance `C_eff(PVT)` in `/opt/ngspice47/bin/ngspice` on real `.mag`-extracted PEX netlists at operating VDD (`1.8 V` / `3.3 V`).
   - Extract true ESR directly from the `.mag` polygons/vias/contacts using a 3D FVM zero-GMIN Tellegen solver with `sky130A.tech` 25 °C nominal & 100 °C worst-case sheet/via resistances (`poly=48.2/55.8 Ω/sq`, `polycont=152 Ω/cut`, `ndiffc=185 Ω/cut`, `via1=4.5/10 Ω`, `via2/3=3.41/8 Ω`, `via4=0.38/0.89 Ω`) coupled to an ngspice-calibrated N-segment distributed MOS channel `R_ch(PVT)` ladder (see `verification/layout/decap_5g_tiles_v2.py`).

## Low-ESR Unit Tile Design Rules (`M5 = 0%`)
1. **Full-Bay `MIM1` (`M3-M4`) Over `MIM2`**: avoid `cap_mim_m3_2` inside unit tiles—it consumes `M5` and blocks top-level power combs. A full-bay single-tier `MIM1` delivers higher capacitance while keeping strict `M5 = 0%`.
2. **Double-Ended Poly + Multi-Cut Vias**: strap BOTH ends of every poly finger with dense `polycont` + `viali` arrays (`4×` lower poly R), use `L ≈ 1.0 µm` Pareto-optimal fingers (verify gate leakage across `FF 1.95 V 85 °C`), and place wide `>= 1.8 µm` symmetric `M4 VDD` / `M4 VSS` access bars backed by dozens of `via1`/`via2`/`via3` cuts (zero single-via bottlenecks).
3. **Damped Tiles Without Wasting Area**: place a compact `res_high_po_5p73` damping resistor (`~95–100 Ω/tile`) under the full `MIM1` bay beside slightly fewer MOS fingers to retain `> 1.0 pF/tile` while providing controlled parallel bank damping (`5–15 Ω`).
4. **Verify DRC on ALL Tiling Modes**: run Magic `drc(full) == 0` on each unit cell, `2×2` homogeneous arrays, a `2×2` mixed-type array, and a strapped `3×4` M4/M5 bank.

## Chip-Top Bank Strapping & Anti-Resonance Rules
1. **Forbidden Return Paths**: NEVER tie decap bank VSS to a `1.6 µm` P+ substrate guard moat (adds `6–21 Ω` AND injects HF switching noise into the substrate moat), NEVER use `0.90 µm` single-rail M2 U-turns, and NEVER route `DEC_Q` around an outer perimeter detour.
2. **M4/M5 Interdigitated Comb**: strap banks with wide vertical `M5` VDD/VSS stripes tied via multi-cut `via4` arrays to every tile's `M4` bars and directly into the nearest domain `M5` VDD and `M5` VSS trunks (`R_bank <= 1.0 Ω` @ 100 °C WC).
3. **Check Undamped High-Q Anti-Resonance**: once parasitic moat/tile ESR is eliminated, check every bondwire/LDO domain for high-Q LC peaking (`L_pkg || C_bank`). Specifically, on `VDD_HV33` (`12 × hv33` tiles, `0.79 Ω` bank), split into **`4` direct + `8` sub-bank damped via a shared `~15 Ω` `res_high_po` strip** (100% 3.3 V SOA) to suppress `Z_pk` (`105.5 -> 37.3 Ω`); on LDO-fed `VDD_Q`, use **`~25%` damped mix (`18D/6R`)** to flatten the `4.8 GHz` `DEC_Q <-> C_macro` bump without hurting 2.5 GHz decoupling.
