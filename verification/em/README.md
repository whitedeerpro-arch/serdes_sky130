# 5G Plan-C LC-VCO Full-Wave 3D EM Verification (`openEMS`)

Full-wave 3D FDTD electromagnetic verification of the SKY130A 5.0 GHz 45° octagonal LC-VCO inductor (`vco5g_ind_oct_2n5_pdk`) and its real Plan-C chip-top metal environment (`serdes_5g_top_pdk`).

## Scripts

- [`run_vco_5g_openems.py`](run_vco_5g_openems.py): Generates SKY130A BEOL + substrate CSXCAD 3D geometries via Octave (`openems-0.0.35` / `csxcad-0.0.35`), runs `/usr/bin/openEMS sim.xml --numThreads=2` sequentially across all scenarios (`iso_oct_coarse`, `iso_oct_refined`, `plan_c_current`, `em_hardened_slit`, and `sweep_{closed,slit}_{26,45,65}`), and extracts wideband `0.5–10 GHz` $L_{\mathrm{eff}}(f)$, $Q(f)$, $R_{\mathrm{ser}}(f)$, SRF, $50\,\Omega$ $|S_{p1}(f)|$, and mutual inductance $M(f)$.
- [`analyze_vco_em_coupling.py`](analyze_vco_em_coupling.py): Aggregates Part A (`lc_vco_5g_oct_pdk` M4 guard-ring repair + CPEX regression) and Part B (`openEMS` 3D EM scenarios) into `results/em/vco_5g_openems_20261127/summary.json` and generates comparison plots.

## Usage

```bash
# Run all openEMS 3D FDTD scenarios sequentially (2 threads, <500 MB RAM)
uv run python verification/em/run_vco_5g_openems.py

# Analyze results and generate summary.json + plots
uv run python verification/em/analyze_vco_em_coupling.py
```

## Notes

- Uses `/usr/bin/octave --quiet` + `/usr/bin/openEMS` rather than the broken system Python 3.8 `openEMS` wheel.
- No large 3D HDF5 field dumps are generated; only ASCII port voltage/current waveforms (`port_ut*`, `port_it*`), CSXCAD scripts, and compact JSON/PNG outputs are kept under `results/em/vco_5g_openems_20261127/`.
