---
name: sky130-openroad-mixed-signal-pnr
description: >-
  Use this skill when synthesizing, floorplanning, pin-co-optimizing, or running
  OpenROAD/OpenRCX/OpenSTA/Magic/Netgen signoff on SKY130A digital macros
  integrated into a mixed-signal SerDes chip top (e.g., v4p1 or v4p2_testchip).
---

# SKY130A Mixed-Signal Digital Macro PnR & Chip-Top Co-Optimization

## 1. Pin-Edge Co-Optimization With Analog Neighbors
Never let OpenROAD place pins blindly on a mixed-signal macro—define an explicit cardinal pin contract from the chip-top floorplan first:
- **Zero-Crossing Data Buses**: snap the 33-bit RX data/edge/word-clock bus (`rx_word_clk`, `rx_phys[0..31]`) along the South edge to match `rx_top_5g`'s exact North pin X coordinates (`count_1d_crossings == 0`, `max_dx <= 0.25 µm`).
- **Grouped Signal Bays**: segregate South TX data/CSR, West RX PI control (`rx_select_a/b`, `rx_fine_b`), West PLL/analog control, and North padring/SPI pins into non-overlapping edge intervals with `region_violations == 0`.
- **East Power Grid Alignment**: export uniform East `VPWR` and `VGND` `metal5` stripes at fixed pitches so the chip-top `VDD_D` and `VSS` rings tie directly with zero detours.

## 2. Clean RTL & Synthesis Hygiene
- Keep test-chip wrappers (SPI Mode-0 CSR slave, PRBS7/15/31 gen/chk, 42-bit BER atomic CDC snapshot, `test_mode=1` auto-bringup) as a clean wrapper around the unmodified core (`serdes_digital_top_v4`), verified by Verilator regression (`8/8` scenarios) before PnR.
- Ensure SPI CSR clock (`<= 20 MHz`) is **100% PLL-independent** so bringup and debug work even if the PLL has not locked yet.
- Audit CDC synchronizers post-PnR: enforce `cdc_sync1_violations == 0` (`sync1` flip-flop fanout strictly `1` to `sync2`, zero combinational logic between stages).

## 3. Multi-Corner ±5% OCV OpenRCX SPEF STA
Run OpenSTA on real OpenRCX-extracted SPEF across all 6 PVT corners with `early = 0.95 / late = 1.05` OCV derating:
- Nominal/Fast: `tt_025C_1v80`, `ff_n40C_1v95`, `ff_100C_1v95`.
- Slow: `ss_100C_1v60`, `ss_n40C_1v65_interp` (generated via `verification/unit_checks/interp_sky130_ss_n40c_1v65.py`), and `ss_n40C_1v60`.
- **Honest Boundary Reporting**: if a compact high-utilization (`~89%`) first-silicon test-chip wrapper passes `TT`/`FF` Setup+Hold and all-6-corner Hold (`hold_tns == 0`) while showing negative `SS` cold Setup slack, record the exact `WNS`/`TNS` transparently in `summary.json` and the signoff catalog—never mask or weaken STA constraints.

## 4. Hard Physical Signoff & Chip-Top Proxy Staging
1. **PnR Gates**: `openroad_drt_drvs == 0`, `antenna_violations == 0`, `pin_region_violations == 0`, `cdc_sync1_violations == 0`, decap cells inserted and capacitance quantified (`pF`).
2. **Macro Signoff**: run Magic `drc(full) == 0` and Netgen `LVS == MATCH` against the synthesized `_pg.v` / SPICE netlist.
3. **Chip-Top `.gds -> .mag` Staging**: import the signed-off `.gds` into a hierarchical `.mag` proxy via `magicutil.run_magic` (`gds read`, `save`) inside the chip-top work directory (never commit heavy `.gds`/`.mag`/`.def`/`_pg.v` binaries—`.gitignore` keeps only `.sv`, `.v`, `summary.json`, `.png`, and the reproducible Python PnR runner).
