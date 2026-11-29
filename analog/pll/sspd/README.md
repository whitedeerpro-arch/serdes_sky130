# `sspd_5g_pdk` — 5.0 GHz Switchable Sub-Sampling Phase Detector & Charge Pump

100% real SKY130A PDK (`1.8 V`, zero poly resistors, zero ideal components) auxiliary low-jitter sub-sampling phase-locking path for the 5.0 Gb/s Plan-C LC-PLL (`f_ref = 250 MHz`, `f_vco = 5.0 GHz`, `N = 20`).

## Headline Post-Layout CPEX Results (`sspd_5g_pdk_cpex.spice`, 649 par caps)

| Metric | Spec / Baseline | Verified CPEX Result | Status |
|---|---|---|---|
| **TT RMS Jitter (`10 kHz–100 MHz`, Spec LF3)** | `< 80 fs` (Type-II: `221.2–246.4 fs`) | **`75.00 fs`** (`75.33 fs` conservative 1/f; `-66.1%` vs retuned Type-II) | **PASS** |
| **TT RMS Jitter (`Plan-C PEX LF`, `18k` / `12k`)** | `< 80 fs` | **`62.98 fs`** (`18k`) / **`57.74 fs`** (`12k`) | **PASS** |
| **FF +85°C RMS Jitter (`PEX18` / `PEX12` / `LF3`)** | — | `73.45 fs` / `69.49 fs` / `86.98 fs` | PASS (`<80 fs` PEX) |
| **Phase Detector Gain `K_SSPD,5G` (TT)** | Optimal `~3–5 µA/rad` | **`4.60 µA/rad_5G`** (`9.20 µA/rad_2.5G`), `τ_pul = 445 ps` (`α = 0.111`) | **PASS** |
| **Static Phase Offset (6 PVT Corners)** | Small vs `±100 ps` | **`-3.39 .. +0.08 ps`** (`-2.48 ps` TT) | **PASS** |
| **Capture Range (6 PVT Corners)** | Monotonic pull-in | Full **`±150 ps`** verified (`±200 ps` half-period) across TT/SS-40/SS85/FF85/SF/FS | **PASS** |
| **Hi-Z Off-State Leakage (`sspd_active = 0`)** | `< 50 nA` | **`0.7–1.9 pA` DC / `0.75–7.19 nA` transient** across all 6 corners (`5.81 nA` TT) | **PASS** |
| **Real `div2` 250 MHz Kickback Tone** | Low tank pulling | **`0.028 mVpk`** @ 250 MHz (`2.5G±250M` sidebands `-63 dBc`) | **PASS** |
| **Steady-State `Vctrl` 250 MHz Ref Spur** | Low ref spur | **`-102.8 dBc`** after `R3/C3` (`25.6 µVpk`; `-95.7 dBc` pre-R3/C3) | **PASS** |
| **Closed-Loop Handoff / Async Fallback** | Glitch-free / fast OOL | Handoff `ΔVctrl = 7.81 mV` (`Δt_pk = 9.03 ps`); async fallback **`0.71 ns`** (`cp_active` ON in `0.58 ns`) | **PASS** |
| **Active / Standby Power (TT 1.8 V)** | Low overhead | **`3.50 mW`** active / **`97.9 µW`** (`54.4 µA`) standby | **PASS** |
| **Physical Signoff (`sspd_5g_pdk.mag`/`.gds`)** | `<= 65 × 55 µm`, `M5 = 0%`, `DRC=0`, `LVS=MATCH` | **`63.7 × 52.49 µm` (`3343.6 µm²`), `M5 = 0%`, `DRC = 0`, `LVS = MATCH` (`0` prop err, `13/13` ports)** | **PASS** |

## Architecture & Design Rationale

1. **Why Sample the 2.5 GHz `÷2` Clock (`clkp`/`clkn`)**:
   - Directly taps `lc_vco_5g_oct_pdk`'s existing `vco5g_oct_div2_quad` differential I output (`V_cm = 1.42–1.62 V`, `V_diff,pp = 0.96–1.40 V`, `R_src ≈ 322–452 Ω`), isolating the 5.0 GHz LC tank from 250 MHz sampling kickback and frequency pulling.
   - Provides a `±100 ps` linear / `±200 ps` monotonic capture half-period — well matched to Type-II `phase_window_pdk` lock-handoff accuracy.
2. **Five Sub-Blocks (`analog/pll/sspd/spice/sspd_5g_pdk.spice`, 203 merged devices)**:
   - **`sspd_ctrl`**: Glitch-free 2-cycle lock synchronizer (`2 × sky130_fd_sc_hd__dfrtp_1` clocked on `ref_b` = `~ref` so `sspd_active` only asserts on `ref` falling edge with zero runt pulses) plus instant asynchronous out-of-lock clear (`lock_ok = sspd_mode_en & lock_det & vctrl_ok & rst_b` -> `0.71 ns` fallback to Type-II `cp_active=1`).
   - **`sspd_pulser`**: Skew-equalized non-overlapping sampler clocks (`smp = ~ref & sspd_active`, static `0` when inactive) and collapse-proof PVT-self-compensating narrow pulser (`pul_pre = ref_d1 & ~delay(ref_d1) & sspd_active`, `τ_pul = 330 ps` FF to `815 ps` SS +85°C, `445 ps` TT -> `α = 0.111`).
   - **`sspd_clk_buf`**: Twin-5T differential-to-single-ended CML-to-CMOS front end (`C_in ≈ 5 fF` onto `div2`) -> `60 fF` MIM AC coupling (`5.2 × 5.2 µm`) with gated CMOS T-gate self-biasing -> matched `4:1` `nfet_01v8_lvt / pfet_01v8` `inv1` (`4/16`) + weak cross-coupled symmetry equalizer `Xk1` (`0.6/2.4`) + push-pull `inv2` (`4/16`). Clean complementary standby clamps pull `I_sb` down to `54 µA` when `sspd_mode_en = 0`.
   - **`sspd_sampler`**: Rail-to-rail CMOS T-gate switches (`3/0.15` LVT NMOS + `6/0.15` PMOS) with half-size complementary dummy switches and matched `5.2 × 5.2 µm` MIM sampling caps (`58.2 fF` MIM + `~14.2 fF` CPEX wiring = `72.4 fF`, `kT/C < 2 fs` closed-loop).
   - **`sspd_sscp`**: `20 µA` 5T differential-to-single-ended OTA (`Xot 4/1`, `Xsa/Xsb 2/1` LVT NMOS, `Xsla/Xslb 4/0.60` SVT PMOS mirror avoiding `FF +85°C` LVT subthreshold leakage) with `smp_b`-gated tail switch `Xot_en` (eliminating 2.5 GHz tracking-phase `sda` memory), balanced single-node CMOS T-gate steering to `vctrl_ss` on `pul=1`, and a `20 µA` unity-gain SVT-PMOS dummy servo (`V_dum ≈ V_ctrl_ss` + `5.6 × 5.6 µm` MIM) preventing charge-sharing spurs.

## Verified CPEX Breakdown & PVT Summary

### Closed-Loop TT 5.0 GHz Jitter Breakdown (`10 kHz–100 MHz`, Real CPEX `.noise`)

| Loop Filter | UGF (MHz) | PM (°) | VCO (fs) | SSCP (fs) | ClkBuf (fs) | Samp kT/C (fs) | LF Res (fs) | Ref Floor (fs) | **Total (fs)** |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **Spec LF3** (`18k, 18.8p, 1.6p, 2k, 0.6p`) | 6.17 | 29.6 | 41.2 | 29.0 | 17.5 | 1.8 | 33.5 | 40.7 | **75.00** |
| **Plan-C PEX18** (`18k, 18.8p, 0.261p`) | 10.97 | 69.8 | 23.5 | 27.9 | 16.9 | 1.7 | 28.4 | 39.3 | **62.98** |
| **Plan-C PEX12** (`12k, 18.8p, 0.261p`) | 7.59 | 76.3 | 26.5 | 23.4 | 14.1 | 1.5 | 28.4 | 32.8 | **57.74** |
| *Baseline Type-II Retuned (`12k, 400u`)* | *3.10* | *70.6* | *32.4* | *203.4 (CP)* | *—* | *—* | *35.5* | *72.6* | ***221.2*** |

### PVT Transfer, Power & Hi-Z Leakage (All 6 Corners, Real CPEX)

| Corner | `K_5G` (µA/rad) | `τ_pul` (ps) | `t_off` (ps) | `I_pk` (µA) | `P_act` (mW) | `I_sb` (µA) | Hi-Z Leak DC / Tran (nA) |
|---|---:|---:|---:|---|---:|---:|---|
| **TT 1.80V 27°C** | 4.60 | 445 | -2.48 | [-2.52, +1.81] | 3.50 | 54.4 | 0.0013 / 5.81 |
| **SS 1.65V -40°C** | 0.29 | 630 | +0.08 | [-0.88, +1.22] | 1.36 | 60.4 | 0.0007 / 1.32 |
| **SS 1.65V +85°C** | 0.37 | 815 | -0.83 | [-1.41, +1.07] | 2.26 | 48.0 | 0.0007 / 0.75 |
| **FF 1.95V +85°C** | 2.96 | 330 | -3.18 | [-1.44, +0.79] | 5.71 | 58.8 | 0.0019 / 7.19 |
| **SF 1.80V 27°C** | 2.66 | 585 | -2.89 | [-3.15, +2.47] | 3.33 | 51.8 | 0.0013 / 1.34 |
| **FS 1.80V 27°C** | 3.68 | 385 | -3.39 | [-2.20, +1.33] | 3.55 | 65.5 | 0.0013 / 2.64 |

## Operating Boundaries & Integration Notes

- **Bias & `SS` Corner Bandwidth**: Nominal `ibias = 10 µA` (from BIAS v2) places TT (`75.0 fs` LF3 / `63.0 fs` PEX18 / `57.7 fs` PEX12) and FF +85°C (`73.5 fs` PEX18 / `69.5 fs` PEX12) squarely below `< 80 fs`. At `SS 1.65 V`, reduced clock-buffer slew and sampler switch conductance lower `K_5G` to `0.29–0.37 µA/rad` (`UGF ≈ 0.6–0.9 MHz`, yielding `186–201 fs` at `SS -40°C` and `232–254 fs` at `SS +85°C` where the octagonal LC-VCO itself degrades by `+4.6 dB` to `-113.1 dBc/Hz`). Both SS corners remain 100% locked and stable (`PM = 43–62°`); if sub-120 fs SS operation is required at chip-top, boosting `ibias` to `15–20 µA` via BIAS v2 trim or widening the sampler T-gates recovers SS bandwidth.
- **Loop Filter Compatibility**: On `LF3` (`Cp = 1.6 pF`), `PM = 29.6°` (`UGF = 6.17 MHz`) vs `69.8°–76.3°` on Plan-C PEX LF (`Cp = 0.261 pF`). Both lock cleanly and stay well below `< 80 fs` at TT.
- **Pin Map (`63.7 × 52.49 µm`, bbox `[-1.65, -0.24, 62.05, 52.25]`, all pins on `metal3`, `M5 = 0%`)**:
  - **Left (`x = -1.20 µm`)**: `rst_b (0.40)`, `ref (1.96)`, `lock_det (3.52)`, `vctrl_ok (5.08)`, `sspd_mode_en (6.00)`, `vss (11.60)`, `clkp (27.48)`, `clkn (28.26)`.
  - **Right (`x = 61.60 µm`)**: `cp_active (1.18)`, `sspd_active (7.56)`, `ibias (22.80)`, `vctrl_ss (26.70)`, `vdd (51.60)`.

## File Map

- Schematic: [`spice/sspd_5g_pdk.spice`](spice/sspd_5g_pdk.spice)
- Layout Generator: [`layout/build_sspd_5g_pdk.py`](layout/build_sspd_5g_pdk.py)
- Physical Artifacts: [`layout/variants/sspd_5g_pdk/`](layout/variants/sspd_5g_pdk/) (`.mag`, `.gds`, `_lvs.spice`, `_cpex.spice`, `.png`, `summary.json`)
- Verification Suite: [`tb/verify_sspd_5g.py`](tb/verify_sspd_5g.py)
- Verification Results & Plots: [`../../../results/analog/pll/sspd_5g_20261127/summary.json`](../../../results/analog/pll/sspd_5g_20261127/summary.json) (`sspd_5g_pvt_transfer.png`, `sspd_5g_phase_noise_jitter.png`, `sspd_5g_handoff_fallback.png`)
