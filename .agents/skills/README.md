# Workspace Skills Index (`.agents/skills/`)

All project-level skills in this directory are automatically discovered by Antigravity via progressive disclosure (only `name` and `description` are loaded until a task triggers the skill) and are version-controlled in git for seamless cross-agent handoff.

| Skill | Scope & Trigger | Primary Repo Anchors |
|---|---|---|
| [`sky130-analog-layout`](sky130-analog-layout/SKILL.md) | 5-stage senior analog macro layout flow (intent → port plan → Pareto floorplan → topology placement → routing & quantitative gates + batch EDA hygiene) | `analog/**/layout/`, `verification/layout/magicutil.py`, `verification/layout/precheck.py` |
| [`sky130-analog-sim-flow`](sky130-analog-sim-flow/SKILL.md) | SKY130A + ngspice 47 simulation, `serdes_flow.spice` batch/resume execution, 45-PVT & MC mismatch campaigns, `gm/Id` + Pareto sizing, ISF phase noise, CPEX/RCX gates & ngspice pitfalls | `src/serdes_flow/{spice,corners,mc,gmid,opt,balance,boundary,watch,audit,doctor}.py`, `docs/verification/` |
| [`sky130-chip-top-signoff`](sky130-chip-top-signoff/SKILL.md) | Multi-domain chip-top assembly, padring/ESD clearances, fast Python pre-checks, Magic `drc(full)` & `--dump-drc`, strict hierarchical `ext2spice lvs`, 2D FVM static IR/EM, silicon & wirebond plots | `verification/layout/precheck.py`, `build_chip_top_5g*_pdk.py`, `analyze_chip_5g*_ir_em.py`, `plot_chip_top_5g*_pdk.py` |
| [`sky130-decap-pdn-audit`](sky130-decap-pdn-audit/SKILL.md) | Low-ESR `M5=0%` decap unit tiles, M4/M5 comb strapping, true FVM ESR extraction (avoiding `extresist`/BSIM4 blind spots), and distributed-RC anti-resonance damping | `verification/layout/decap_5g_tiles_v2.py`, `verification/stability/verify_5g_pdn_distributed_rc.py` |
| [`sky130-rf-em-openems`](sky130-rf-em-openems/SKILL.md) | 3D full-wave FDTD EM simulation of SKY130A inductors, T-Coils, eddy-current loops & victim coupling with `/usr/bin/openEMS` | `verification/em/run_vco_5g_openems.py`, `analog/io/hs_5g/` |
| [`sky130-io-esd-padring`](sky130-io-esd-padring/SKILL.md) | 5G octagonal HS I/O + `openEMS` bridged T-Coils, 1.8 V / 3.3 V RC BigFET ESD clamps, custom QFN padring cells & `sky130_ef_io` benchmark gates | `analog/io/hs_5g/`, `analog/io/padring_5g/`, `analog/io/aux_5g/` |
| [`sky130-openroad-mixed-signal-pnr`](sky130-openroad-mixed-signal-pnr/SKILL.md) | Pin-co-optimized OpenROAD/OpenRCX/OpenSTA PnR for SerDes digital macros, ±5% OCV 6-corner STA, CDC `sync1` check, and `.gds -> .mag` chip-top staging | `digital/pnr/run_v4p1_5g_coopt_pnr.py`, `digital/pnr/run_v4p2_testchip_pnr.py` |
