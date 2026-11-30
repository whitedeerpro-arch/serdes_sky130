# Simple SerDes — SKY130A 1.8 V Dual-Rate 4/5 Gb/s NRZ SerDes

An open-source **Dual-Rate 4/5 Gb/s NRZ SerDes** design in **SkyWater SKY130A (130 nm CMOS, 1.8 V)**, implemented with ngspice 47, Magic, Netgen, KLayout, OpenROAD, OpenRCX, OpenSTA, and Yosys (with VCS SDF GLS used on the 4G digital signoff baseline).

As of **2026-11-30**, the repository converges on verified SKY130A physical design baselines (core-only / unpackaged PHY hard-IP), plus a parallel experimental packaged QFN-48 test-chip branch:
- **Latest Full-Swing + HS I/O Core — 5.0 Gb/s SerDes v3 (`serdes_5g_top_v3_pdk`)**: `1032 × 684 µm = 0.7059 mm²` (`+10.3%` area / `0 µm` height growth vs `v2_roomy`), integrating **20 signed-off SKY130A PDK macros** — including the replanned compact full-swing (`400–1000 mVppd`) TX v6 R2 (`-29.0%` area with built-in `6×1` `28 pF` slim-strip LDO), 4× custom 5G HS I/O cells (45° octagonal M5 pads + 2.0 kV ESD + `openEMS` 3D EM bridged T-Coils, 90° orthogonal TX/RX `82 µm` GSSG pitch), 2× 1.8 V active RC BigFET ESD clamps, PI v4 (`rx_top_5g_pdk`), and upgraded programmable PLL/SSPD — plus 170 low-ESR v2 decap tiles (`200.91 + 28 = 228.91 pF`). Signed off at Magic full **`DRC = 0`**, `64.85 MB` merged GDSII, strict hierarchical `ext2spice lvs` (**`91/91` connect, `59/59` isolate**, VCO-internal check), and real-geometry 2D FVM static IR/EM **`8/8 PASS`**.
- **Compact 400 mVppd Core Baseline — 5.0 Gb/s Plan-C v2 (`serdes_5g_top_pdk`, `v2_roomy`)**: `936 × 684 µm = 0.6402 mm²`, 14 signed-off SKY130A PDK macros, 139 low-ESR v2 decap tiles (`163.91 pF`), Magic full `DRC = 0`, `58.85 MB` GDSII, hierarchical LVS `65/65` connect & `50/50` isolate, and 8/8 static IR/EM. Since 2026-11-28, 4 Gb/s is no longer a separate operating point; derived rates are planned via dividers/oversampling.
- **4.0 Gb/s Inductorless Ring-VCO Reference Baseline (`v1.0` / `full_v8`)**: `845.4 × 601.4 µm = 0.5084 mm²` core (`full_v8` Magic `DRC = 0`), retained cleanly as an inductorless 4G reference.
- **Parallel Experimental Test-Chip Branch (non-mainline) — QFN-48 Packaged Test-Chip (`serdes_5g_testchip_pdk`)**: `1634 × 1259 µm = 2.057 mm²` die with 69 real PDK macros (SPI/PRBS/42b-BER wrapper `v4p2_testchip`, `refclk_rx_250m`, `atest_mux_5g`, custom 44-pad QFN-48 padring, 4× HS I/O, 5× ESD clamps, 155 v2 decap tiles = `252.5 pF`, seal ring), signed off at Magic `DRC = 0`, `85.58 MB` GDSII, hierarchical LVS `73/73` & `38/38`, and 48-pad 2D FVM `8/8` IR/EM (`results/catalog/serdes_5g_testchip_signoff_20261130.json`). Maintained as a parallel experimental test-chip branch and does not replace the core PHY baselines above.

![5G SerDes v3 full-chip silicon layout with octagonal HS I/O & T-Coils (Magic DRC = 0, Hier LVS 91/91 & 59/59)](docs/figures/layout/serdes_5g_top_v3_pdk_20261129.png)

## Architecture

- **5G Clocking & Supply**: 250 MHz reference → 5.0 GHz octagonal LC-VCO + quadrature ÷2 (`lc_vco_5g_oct_pdk`, guard-ring fixed + NW `50 µm` EM slit), dual-rate A/B divider ÷10 (`div_ab_5g_v2_pdk`), programmable PFD (`VDD_A`) / CP v5 / 3rd-order VSS-ref LF / PLL Monitor v2 / switchable `< 80 fs` SSPD, and 5G I/Q CML→CMOS clock host, powered by HV18 Kelvin LDO (`v2_cur_kelvin_pdk`) and BIAS v2. *(4G reference uses 2 GHz 4-stage ring VCO `r6` + PTAT `28/66`, SAFF-TSPC ÷8, and 4× `r5` receivers.)*
- **TX**: Static CMOS 16:4 serializer + four-phase SST line driver with 2-tap FFE: full-swing `400/600/800/1000 mVppd` + `tx_ei` TG-SST (`v6_r2_pdk` & `v6_pdk`) and 400 mVppd baseline (`v5_pdk`; 4G `v4_pdk`).
- **RX & Custom 5G HS I/O**: On-die 100 Ω termination + W3 shunt-peaked CTLE + 2.5 GHz `4→8` I/Q CMOS phase interpolator v4 + 5G quarter-rate Double-Tail samplers (`rx_top_5g_pdk`; 4G `v2_pdk`), paired with custom `60 µm` octagonal pads + 2.0 kV ESD + `openEMS` `M5/(M4||M3)` bridged T-Coils (`analog/io/hs_5g/`).
- **Digital**: Pin-co-optimized 32-bit down-clocked top `serdes_digital_top_v4` (`v4p1`, `160 MHz × 32-bit` host, zero-crossing 33-bit RX bus alignment, BBPD CDR, and async FIFO; 4G reference `serdes_digital_top_v3`).

Authoritative verification metrics, stimulus/load boundaries, and open tapeout-closure items live in **[docs/status/current.md](docs/status/current.md)**. The next-version roadmap (power/PPA ladder, clock & rate architecture, PCIe/USB alignment, I/O) lives in [docs/status/next_iteration.md](docs/status/next_iteration.md). Machine-readable signoff ledgers are indexed in [serdes_5g_v3_signoff_20261129.json](results/catalog/serdes_5g_v3_signoff_20261129.json), [serdes_5g_signoff_20261128.json](results/catalog/serdes_5g_signoff_20261128.json), [serdes_5g_signoff_20261126.json](results/catalog/serdes_5g_signoff_20261126.json), [chip_physical_audit_20261126.json](results/catalog/chip_physical_audit_20261126.json), [mainline_working_revision.toml](config/mainline_working_revision.toml), and [v1_0_subsystem_evidence.json](results/catalog/v1_0_subsystem_evidence.json).

## Repository Layout

```text
simple_serdes_fork1/
├── .agents/skills/     # Project-level SKY130 engineering skills (analog/RF-EM/PDN/IO/PnR/chip-top signoff)
├── analog/
│   ├── pll/            # 5G LC-VCO (vco_5g/), 4G Ring-VCO (vco/), dual-rate & SAFF dividers (divider/), cp/, loop_filter/, pfd/, sspd/, coarse/, top/
│   ├── tx/             # TX CMOS/SST: sst/ (5G v6_r2_pdk / v6_pdk / v5_pdk + 4G v4_pdk)
│   ├── rx/             # RX CMOS: cmos_rx/ (5G rx_top_5g_pdk w/ PI v4 + 4G v2_pdk)
│   ├── io/             # Custom 5G HS I/O + T-Coil/ESD (hs_5g/), aux analog (aux_5g/), QFN-48 padring (padring_5g/)
│   ├── ldo/            # HV18 native-NMOS quiet LDO (v2_cur_kelvin_pdk & v2_cur_pdk + bias_filter_r4)
│   ├── bias/           # Bandgap reference & current distribution (BIAS v2)
│   ├── common/         # Shared analog primitives (cml_to_cmos/ r5, devices/, monitor/)
│   └── layout/         # Shared SKY130A Magic/PDK layout engine & preview utilities
├── digital/
│   ├── pnr/            # 5G 32-bit RTL (rtl_v4_32b/), test-chip wrapper (rtl_v4p2_testchip/), 4G RTL (rtl_v3/), OpenROAD P&R runners & variants
│   ├── pll/ tx/ rx/    # Subsystem behavioral RTL & unit testbenches
├── src/serdes_flow/    # Python simulation, PVT/MC, eye/jitter analysis, SKY130 gm/Id & Pareto optimizer (gmid/opt)
├── verification/       # Channel S4P models (C0–C5), 5G/4G chip-top builders, precheck/magicutil, 2D FVM IR/EM, openEMS EM, PDN stability
├── docs/               # Specifications, current status, module design docs, layout signoff reports, figures
├── config/             # PDK/tool configs, working revisions, boundary conditions, design catalog
├── tests/              # Pytest regression suite (netlist, layout precheck/magicutil, router/floorplan, gmid/opt, doc-link & skill integrity)
└── web/design/         # Interactive browser-based design workbench
```

> Git carries sources, compact summaries, and selected previews. Heavy `.gds`/`.mag`/`.spef` deliverables and raw waveforms stay on local disk (regenerable via tracked Python builders). Retired historical evolution logs and early CML / `v0.1` snapshots are preserved in git history (`v1.0` / `b10e989`).

## Quick Start

```bash
# 1. Install Python environment (Python 3.12 + numpy/scipy/matplotlib/pytest)
uv sync

# 2. (Optional on a new host) Copy config/local.toml.example -> config/local.toml, then run preflight doctor
uv run python -m serdes_flow.doctor

# 3. Run the full repository verification & doc-integrity test suite
uv run pytest -q

# 4. Verify repository hygiene & physical layout signoff ledger
uv run python verification/maintenance/repository_hygiene.py audit
uv run python -m serdes_flow.layout.audit

# 5. Launch the interactive design workbench
uv run python -m serdes_flow.design_viewer --open
```

Simulator & PDK paths are configured in [config/pdk.toml](config/pdk.toml) and [config/tools.toml](config/tools.toml) with portable environment-variable & git-ignored `config/local.toml` overrides (see [config/local.toml.example](config/local.toml.example)). Contributor conventions and the reusable cross-project migration playbook are documented in [AGENTS.md](AGENTS.md), [docs/README.md](docs/README.md), and [docs/overview/template_playbook.md](docs/overview/template_playbook.md).

## Documentation Map

| Topic | Entry Point |
|---|---|
| Authoritative Status & Verification Boundaries | [docs/status/current.md](docs/status/current.md) |
| Execution Plan, First-Silicon DFT & Tapeout Order | [docs/status/prelayout_plan.md](docs/status/prelayout_plan.md), [docs/status/open_issues.md](docs/status/open_issues.md) |
| Module Design Index (5G Plan-C & 4G Ring-VCO) | [docs/design/README.md](docs/design/README.md) |
| Physical Layout, Chip Floorplan & 2026-11-26 Audit | [docs/layout/README.md](docs/layout/README.md), [chip_floorplan_20261123.md](docs/layout/chip_floorplan_20261123.md) |
| Architecture, Specs, Area & Module Map | [docs/overview/architecture.md](docs/overview/architecture.md), [docs/overview/spec.md](docs/overview/spec.md), [docs/overview/area.md](docs/overview/area.md), [docs/overview/development_map.md](docs/overview/development_map.md) |
| Migration, After-Work Audit & Template Playbook | [docs/overview/template_playbook.md](docs/overview/template_playbook.md) |
| Verification Methods, Jitter/Stats & $g_m/I_D$ Optimizer | [docs/verification/methods.md](docs/verification/methods.md), [docs/verification/optimization_toolkit.md](docs/verification/optimization_toolkit.md) |
| Interactive Design Workbench | [web/design/index.html](web/design/index.html) ([guide](web/design/README.md)) |
| Next-Version Roadmap (Power/PPA, Clocking, PCIe/USB, I/O) | [docs/status/next_iteration.md](docs/status/next_iteration.md) |
| Evidence Catalog & Retired Artifact Receipts | [results/catalog/README.md](results/catalog/README.md), [serdes_5g_signoff_20261128.json](results/catalog/serdes_5g_signoff_20261128.json) |
