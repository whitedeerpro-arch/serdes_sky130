---
name: sky130-analog-sim-flow
description: >-
  Use this skill when designing, sizing, simulating, debugging, or signing off
  SKY130A analog or mixed-signal circuits with ngspice 47 in this repository.
  Covers portable tool/PDK resolution, serdes_flow.spice batch execution and
  case-level resume, 45-corner PVT sweeps, Monte Carlo mismatch, gm/Id + Pareto
  sizing, ISF phase noise/jitter, boundary conditions, watch/audit diagnostics,
  CPEX/RCX post-layout verification, and SKY130A/ngspice 47 traps.
---

# SKY130A Analog Circuit Simulation, Sizing & Verification Runbook

## 1. Environment, Single Source of Truth & Host Resource Discipline
1. **Zero Hardcoded Paths**: Never hardcode `/home/host/...`, `/opt/ngspice47/bin/ngspice`, or PDK paths in scripts or decks. Always resolve through `serdes_flow.project` (`ngspice()`, `model_library()`, `stdcell_spice()`, `pdk_installation_id()`, `ROOT`), which honors `NGSPICE_BIN` / `PDK_ROOT` / `PDKPATH` / git-ignored `config/local.toml` before falling back to `config/tools.toml` and `config/pdk.toml`.
2. **Preflight on New Hosts**: Run `uv run python -m serdes_flow.doctor` and require `0 FAIL` before launching campaigns. Never use legacy system `ngspice`; require **`ngspice >= 40`** (host baseline: `ngspice 47`).
3. **Mandatory `.spiceinit` & Thread/Memory Caps**: Every run directory must carry `.spiceinit` with `set ngbehavior=hsa` and `set num_threads=1` plus `OMP_NUM_THREADS=1` (without single-threading, 4 parallel jobs oversubscribe 8 vCPUs, slowing DC sweeps `~30×` and freezing the VM). Keep `serdes_flow.spice`'s `RLIMIT_AS` cap (`SERDES_NGSPICE_MEM_GB`, default `3 GB`) active so a runaway job cannot swap out the `~7 GB` host.
4. **Host-Wide Concurrency Cap (`<= 4`)**: Never exceed **4 concurrent `ngspice` processes** across *all* campaigns and agents combined. Before launching, inspect live occupancy via `serdes_flow.watch.ngspice_cwds()` (or `pgrep -x ngspice | wc -l`) **and** check/register active quotas in [`docs/work_packages/collaboration.md`](../../../docs/work_packages/collaboration.md).
5. **Disk Hygiene (`/home` is `~47 GB`)**: Store waveforms as binary `.raw` (not ASCII `.tsv`), strip startup history with `skip_output_before`, gzip cold waveforms (`verification/maintenance/compress_waveforms.py`), and offload bulky archives to `/opt/serdes_archive` via `verification/maintenance/waveform_archive.py archive` when free disk drops.

## 2. Standard Execution Protocol (Do NOT Bypass `serdes_flow.spice`)
Ad-hoc `subprocess.run(["ngspice", ...])` breaks `.spiceinit`, `OMP_NUM_THREADS=1`, `RLIMIT_AS`, SHA-256 provenance, atomic `execution.json`, and smoke gating. Always drive `ngspice` through `serdes_flow.spice`:
1. **Pure DUTs & Strict Template Rendering**: Keep `analog/**/spice/` DUT files free of ideal loads, absolute paths, and `.end`. Render `tb/<case>/*.cir.in` with `spice.render(template, **values)` + `spice.corner_values(cond)` (raises `KeyError` on any unfilled `@KEY@`).
2. **Binary Raw & Startup Trimming**: Apply `spice.binary_output(deck)` (converts `wrdata *.tsv` to `set filetype=binary` + `write *.raw`, `~58%` smaller, full float64) and `spice.skip_output_before(deck, tstart)` (evolves from `t=0` with unchanged `tmax` while omitting startup points from disk). Load results via `spice.read_raw(path)` or `spice.Waves(path)` — handles `.raw`/`.raw.gz`/`.tsv`/`.tsv.gz` and supports both **real transient** and **complex AC** binary raw files.
3. **Smoke-Gated Batch Execution & Case-Level Resume**:
   - Use `spice.run(deck, run_dir, files=..., timeout_s=..., meta=...)` and `spice.run_many(jobs, workers<=4, smoke=True)`. Keep `smoke=True` whenever DUT variants change (runs job 0 to `1 ns` past first saved point in `<run_dir>.smoke` and aborts early on errors/missing outputs).
   - For long multi-case campaigns, resume per case via `spice.case_output(campaign, deck, name, t_end=...)` + `spice.next_run_dir(campaign, deck)` (retries land in `<deck>.rN` without overwriting). **Always pass `t_end`**: a transient aborted by `timestep too small` still executes `.control` `write` and dumps a truncated file that looks complete without an end-time check!
4. **Amortize the `~15 s` SKY130 Model-Load Cost (and Avoid the `reset` Trap)**:
   - Merge short OP/DC/AC/short-tran analyses per process corner inside `.control` using `alter V... dc=...` and `option temp=...` (scale `timeout_s` with case count).
   - **CRITICAL `reset` Trap**: `reset` reverts temperature to `27 °C`, silently invalidating hot/cold corners! Always issue `option temp=...` / `set temp=...` **AFTER** `reset`, and confirm actual `TEMP`, supply, and `.lib` section in `simulator.log`.
   - For opt-in nominal speedups (`11.5–12.5×` on short decks, `346 -> 24 MB` RSS), use `serdes_flow.model_library.build(...)` (nominal MOS/passive corners only — refuses MC sections; cross-check any new DUT against the full library first). Use `serdes_flow.rcorner` (`to_pdk` / `to_pdk_fixed` for layout-equivalent `2p85`/`1p41` `res_high_po` cards, or `emulate`) when adding real PDK resistor corners to schematic cells.
5. **Append-Only Provenance**: Write every run to a fresh `results/<domain>/<module>/<test>/<run_id>/` (UTC run ID, never overwrite) containing `tb.cir`, copied includes, `.spiceinit`, `simulator.log`, atomic `execution.json` (`deck_sha256`, `inputs_sha256`, `git_revision`, `pdk_installation_id`), and `metrics.json`.

## 3. Structured Analog Design & Sizing Flow (Before Brute-Force Sweeps)
Never brute-force sweep 45 corners on an uncalibrated full chain. Follow the progressive sizing funnel (see [`docs/verification/sizing.md`](../../../docs/verification/sizing.md) & [`docs/verification/optimization_toolkit.md`](../../../docs/verification/optimization_toolkit.md)):
1. **Structural Balance First (`serdes_flow.balance`)**: Fit delay elements (`fit_element`), define paths (`Inst`, `Fixed`, `Knob`) and relations (`Skew`, `Sample`, `Budget`), and run `balance.analyse(...)`. If `lambda_max < 1` or variables hit limits even with ideal elements, it is a **structural problem** — explore alternative topologies rather than tweaking sizes.
2. **Stage-1 $g_m/I_D$ Physical Seed (`serdes_flow.gmid` + `serdes_flow.devices`)**: Size initial `W/L/Id` from SKY130A $g_m/I_D$ tables (`GmIdTable.load` / `from_device_card` / `synthetic_ekv_table` for zero-SPICE unit seeds; `size_for_gm`, `size_for_id`), snap to DRC finger grids via `snap_sky130_width`, and build merged per-corner characterization decks with `build_spice_char_deck`. Reference `analog/common/devices/tb/{gmid,passive_card,mismatch_card}/` for passive, PNP, and Pelgrom cards.
3. **Stage-2 Multi-Corner Surrogate & Pareto Optimization (`serdes_flow.opt` + `serdes_flow.robust_sizing`)**: Run `OptCampaign` (Maximin LHS → 4-parallel Kriging Believer cEI matching the host 4-worker cap → `worst_corner_margin` minimax → `polish_local` → `pareto_front` / `robust_sizing.pareto_mask`) with crash-safe `trials.jsonl` and SHA-256 deduplication. Evaluate on `corners.STRESS` (6 boundary corners) and map single-cell feasibility regions on hard corners before full-chain calibration.
4. **Full 45-PVT & Noise/Jitter Qualification**:
   - Sweep `corners.boundary_first(corners.grid45())` (`TT/SS/FF/SF/FS × 1.65/1.8/1.95 V × -40/27/85 °C` — all 45 must meet spec; only high/low-temp rated BER may relax). For window/code scans, run full scans on stress corners and gate-code mode (endpoints + center, e.g. `--gate-codes`) on the remaining grid. Confirm step-size invariance by halving `tmax` on the weakest corner.
   - **Phase Noise / Jitter (`serdes_flow.pnoise`)**: ngspice lacks PSS/PNOISE; use ISF charge-pulse transients after full amplitude settling (`~14 ns` on hot/slow rings; premature measurement biases frequency `+1.4%`). Cover `>= 1.25` nominal cycles and reject phase gaps `> 0.08` cycle. Use AC single-tone phasor gain — **not** DC `Kvdd` — for high-frequency supply sensitivity (decoupled bias lines roll off HF PSRR).

## 4. Boundary Conditions, Monte Carlo & Campaign Health Diagnostics
1. **Boundary Conditions (`config/boundary_conditions.json` + `serdes_flow.boundary`)**:
   - Register every reused upstream stimulus (edge table, PWL voltage replay, behavioral curve) via `boundary.register(...)` + `boundary.run_record(...)`.
   - Consumers MUST resolve via `boundary.point_run(bc_id, point)` (never search "latest run") and assert downstream input loading via `boundary.input_stage_signature(...)` + `boundary.check_load(bc_id, sig)`. Exploratory overrides (`allow_mismatch=True`) must be recorded as `MISMATCH (allowed)` and cannot serve as signoff evidence.
2. **Monte Carlo (`serdes_flow.mc` + `serdes_flow.stats`)**:
   - Local mismatch uses `<corner>_mm` (`mc_mm_switch=1, mc_pr_switch=0`); never stack the global `mc` section on top of PVT corners (global variation is already covered by the 5 corners).
   - Always use `mc.deck(..., t_end=...)` + `mc.chunks(...)` + `mc.run_many(jobs, workers<=4)` + `mc.completed(jobs)` / `mc.read_all(...)`. `mc.deck` runs one `mc_source` immediately after `setseed` to discard the unseeded load-time draw, enabling paired V/T/trim comparisons.
   - **Preserve `--chunk` for Paired Runs**: chunk seeds are `seed * 1000 + chunk_idx`; changing `--chunk` changes sample identities. Always pass the original `--chunk` when pairing runs or reusing trim codes.
   - **Empirical Per-DUT RAM Sizing**: `mc_source` retains memory per sample (`~115–144 MB/sample` trimmed sampler, `~165–200 MB/sample` ÷8 divider, `~246 MB/sample` VCO — never assume 45 MB). Measure actual RSS first with `mc.deck(..., profile=True)` (`rusage all`) or `verification/mc_profile.py --samples 3`, and size chunks to stay safely under `3 GB` `RLIMIT_AS` (e.g., sampler `--chunk 8 --workers 3`, VCO `--chunk 4 --workers 1`).
   - Report distributions with `serdes_flow.stats`: `summary`, `k_factor` / `tolerance` (`n=200`, 99.73% / 95% conf → `k = 3.28`; do not extrapolate to `3σ` when `|skew|` or `|excess_kurtosis| ~ 1`), Clopper–Pearson `yield_ci` for pass/fail metrics, `budget_rss`, and `pelgrom`.
3. **Live Monitoring & Root-Cause Auditing**:
   - Watch running campaigns read-only: `uv run python -m serdes_flow.watch <campaign> --every 600` (reports `run`, `STALL`, `ERROR`, `DEAD`, `done`, `FAIL`, `pending`).
   - Before retrying or scaling any slow/failed run, audit root cause: `uv run python -m serdes_flow.audit <campaign>` distinguishes `simulation_complete`, `timeout`, `incomplete_output` (truncated waveforms), `interrupted`, `process_failed`, `stuck_in_transient_op`, and `memory_limit_seen` (`Not enough memory` / `approaching max data size`).

## 5. SKY130A + ngspice 47 Pitfalls & Signoff Grading Rules
1. **Noise Spectrum Units (`onoise_spectrum` / `inoise_spectrum`)**: In `ngspice 47`, `set sqrnoise` is **OFF by default**, so `onoise_spectrum` and `inoise_spectrum` report **ASD (`V/sqrt(Hz)` or `A/sqrt(Hz)`)**, NOT PSD (`V^2/Hz`). Always square ASD (or explicitly `set sqrnoise` and sanity-check a resistor against `4kTR`) before integrating RMS noise or jitter!
2. **Verified SKY130A PDK Quirks (ngspice 47)**:
   - **Benign Varactor Warning vs True Errors**: `out of range for cosh` during gmin stepping is benign if OP converges (`spice.log_failures` filters it); never dismiss `error`, `aborted`, `timestep too small`, or `singular matrix`.
   - **Varactor `rg` Noise**: `sky130_fd_pr__cap_var_lvt`'s behavioral `rg` omits `noisy=1`; use `serdes_flow.noise_models.varactor_rg(...)` local overlay (never edit the installed PDK).
   - **`res_high_po` vs `xhigh_po` Thermal Noise**: `ngspice 47` ignores `isnoisy=0` on `res_high_po` (normal Johnson noise), while behavioral `xhigh_po` grossly underestimates thermal noise (`1 MΩ` behaves like `~160 Ω`); avoid `xhigh_po` in noise-sensitive paths.
   - **MIM `mf` Trap**: `cap_mim_m3_1`'s `mf` scales only mismatch variance, **not** nominal capacitance — instantiate parallel MIM devices explicitly.
   - **HV MOS & PNP Mismatch Limits**: 5 V `nfet_g5v0d10v5` / `pfet_g5v0d10v5` have `vth0_slope=0` (only `toxe`/`voff`/`nfactor` vary), MOS mismatch scales as `sqrt(l*w*mult)` (no separate `nf` term), and SKY130 PNP models carry **no mismatch terms** (budget bandgap `VBE` mismatch analytically).
3. **Cold-Corner `-40 °C` DC OP Convergence & `uic` Discipline**:
   - Do **not** blindly add `uic` to bias/LDO/VCO/PLL decks (skipping DC OP leaves large RC filters like `vbias_f` uncharged and can mask startup deadlocks).
   - Convergence ladder: (a) targeted `.nodeset` (initial Newton guess released before final exact OP — e.g. seeding `-40 °C` from the exact `27 °C` OP of the same MOS/VDD/RC corner), (b) controlled `gminsteps` / source stepping, (c) explicit supply ramp (`0 -> VDD`) + `uic` *only* for true cold power-up or symmetric digital-latch startup tests. **Always record init-assisted OP (`.nodeset`) separately from true zero-start cold power-up (`NO .nodeset`).**
4. **Post-Layout CPEX/RCX Identity & Link Signoff Gates**:
   - Before trusting any post-layout waveform, verify extraction identity: exact exported port count/order match, raw/merged device count match, parasitic capacitance sanity (differential `|ΔC|/C <= 2%`), and **`rc_devices_preserved == True`**.
   - On clock-relative serial links, evaluate **both** fixed-UI eye health (bit-center signed margin `>= 75 mV`, edge spread `<= 0.15 UI`, training-only phase — never fit payload) **and** `serdes_flow.serial.bit_mapping` (distinguishes divider start-state bit permutation from eye closure).
5. **Honest Grading & JSON Hygiene**:
   - Simulator `exit_code == 0` **!=** design PASS; always separate execution status from electrical verdict.
   - Metrics without a formal spec threshold must be labeled **`ungraded`**.
   - Represent missing/unmeasurable numbers as JSON **`null`** — **never** emit `NaN` or `Infinity`.
   - Non-oscillating VCO frequency must be **`null`**, never `0`; missing MC crossings remain `NaN`/JSON `null` observations and must be audited separately from electrical yield.
