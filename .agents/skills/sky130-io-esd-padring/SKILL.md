---
name: sky130-io-esd-padring
description: >-
  Use this skill when designing, sizing, laying out, or benchmarking SKY130A
  high-speed RF I/O pads (T-Coil + dual-diode ESD), 1.8 V / 3.3 V active RC
  BigFET rail clamps, custom QFN/wirebond padring cells, or comparing custom I/O
  against official sky130_ef_io / sky130_fd_io libraries.
---

# SKY130A High-Speed I/O, ESD Clamp & Custom Padring Design

## 1. Why Multi-Domain 5G SerDes Uses Custom Padring Over `sky130_ef_io`
Head-to-head real PDK benchmark (`results/analog/io/padring_5g_20261129/padring_vs_sky130_ef_io_benchmark.json`) proved why stock `sky130_ef_io` breaks isolated multi-domain 5G SerDes:
- **12 hidden shared perimeter buses** (`vddio/vssio/vdda/vssa/vccd/vssd/amuxbus...`) force cross-domain coupling across 8 isolated SerDes supplies.
- **`sky130_ef_io__gpiov2_pad_wrapped`** fails standalone Magic `drc(full)` (`541` violations); `analog_esd_pad` has `8` violations and `1182 fF` pad capacitance (vs `420 fF` custom, `-64.5%`).
- **`gpiov2` digital output** fails 25 MHz @ `15 pF` at `SS` (`tr/tf = 9.66/10.99 ns` vs `3.65/2.08 ns` custom).
- Custom `padring_5g_pdk` saves **`-30.2%`** 44-pad area (`0.481 vs 0.689 mm²`) and **`-33.6%`** ring depth (`140 vs 211 µm`) with **`0`** hidden buses and **`0`** Magic `drc(full)` errors.

## 2. High-Speed 5.0 Gb/s I/O Cell Architecture (`analog/io/hs_5g/`)
- **45° Octagonal Pad**: `60 µm` M5 pad (`tri` bevels for low parasitic C and bondability), `78 µm` cell width (`82 µm` GSSG pitch with `4 µm` inter-cell gap).
- **90° Orthogonal TX/RX Placement**: place South `TX_PAD_P/N` perpendicular to East `RX_IN_P/N` with dedicated companion `VSS` GSSG ground pads on both flanks to minimize mutual wirebond crosstalk.
- **Bridged T-Coil**: `openEMS`-verified `M5` top spiral + stitched parallel `M4||M3` bottom spiral + `40 fF` MIM bridge capacitor (`tcoil_52_m43_refined`, `0.00%` reciprocity error on `1.0 µm` mesh). Keep T-Coil strictly uncovered (`M5` over coil forbidden).
- **Target Metrics**: worst-corner `S11(2.5 / 5.0 GHz) <= -23 / -19 dB`, insertion loss `<= 0.5 dB`, end-to-end CPEX link verification with real bondwire (`~0.8 nH`) + `C2_loss6` PCB.

## 3. Non-HS QFN Padring Library Rules (`analog/io/padring_5g/`)
- **Uniform Pitch Slot**: lock all 6 non-HS cell types (`dig_in`, `dig_out`, `analog`, `pwr_1v8`, `pwr_hv33`, `vss`) to identical `78 × 140 µm` slots (`82 µm` pitch) with 45° octagonal outer pads and clean inner-edge `metal4` (power/ground) and `metal3` (signal) ports.
- **HV 3.3 V Supply Pad (`pwr_hv33`)**: use thick-oxide 5 V devices (`nfet_g5v0d10v5` / `pfet_g5v0d10v5`) for the integrated RC-triggered BigFET clamp; never place 1.8 V thin-ox gates on a 3.3 V rail.
- **Power/Ground Trunk EM**: give `vss` and `pwr_1v8` wide `48–54 µm` M5/M4 trunks backed by `~1000` `via4` cuts (`> 320 mA` DC EM rating).

## 4. Mandatory Verification Gates (Every I/O & Clamp Cell)
1. **Physical**: Magic `drc(full) == 0`, `floating_poly == 0`, Netgen `LVS == MATCH` (0 property errors, exact port list), `rc_ok == True`.
2. **2.0 kV JEDEC HBM (4 Modes)**: test `PS`, `NS`, `PD`, `ND` pulses (`1.5 kΩ`, `100 pF`) on extracted CPEX netlists. Require peak `V_core_ox < 6.0 V` for 1.8 V thin-ox gates and `< 8.5 V` for 5 V thick-ox devices; local rail clamp trigger `< 1.0 ns`.
3. **Leakage & False-Trigger Immunity**:
   - `FF 1.95 V / 3.63 V 85 °C` DC leakage `< 0.1 µA` (analog pad `< 1 nA`).
   - `10 µs` supply power-up ramp at `FF 85 °C`: verify active RC BigFET clamp stays firmly off (`< 10 µA` peak).
4. **Auxiliary Analog Front-Ends (`analog/io/aux_5g/`)**:
   - `refclk_rx_250m`: on-die `100 Ω` diff termination, `M5 = 0%`, 5/5 PVT CPEX `< 100 fs RMS` at `800 mVppd` and `48–54%` duty cycle.
   - `atest_mux_5g`: 8:1 guarded mux with high-Z unity-gain op-amp buffer on PLL `Vctrl` (`C_in < 10 fF`, `0 nA` DC load, `M5 = 0%`).
