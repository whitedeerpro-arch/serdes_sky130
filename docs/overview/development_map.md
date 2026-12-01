# 模块地图与设计入口

按 **SerDes → PLL / LDO / Bias / TX / RX / Digital / Channel** 组织。**当前采用组合与验证数字统一见 [current.md](../status/current.md)**，片级版图与 2026-11-26 实装复核见 [chip_floorplan_20261123.md](../layout/chip_floorplan_20261123.md)，完整架构与时钟域见 [architecture.md](architecture.md)。

也可通过 **[交互设计工作台](../../web/design/index.html)**（[使用说明](../../web/design/README.md)）按树形结构浏览模块边界、模型推导与证据。

---

## 1. 5.0 Gb/s 主线（Plan-C v2 `serdes_5g_top_pdk` / SerDes v3 `serdes_5g_top_v3_pdk`）与并行 QFN-48 测试片模块导航

| 模块 | 源码目录 | 权威设计文档 | 签核物理版图 |
|---|---|---|---|
| **5G 八边形 LC-VCO + 正交 ÷2（护环修复版）** | `analog/pll/vco_5g/` | [5G v2 签核台账](../../results/catalog/serdes_5g_signoff_20261128.json) · [pll_loop.md](../design/pll_loop.md) | [`lc_vco_5g_oct_pdk`](../../analog/pll/vco_5g/layout/variants/lc_vco_5g_oct_pdk/summary.json) · [`ind_oct_2n5_pdk`](../../analog/pll/vco_5g/layout/variants/ind_oct_2n5_pdk/summary.json) |
| **5G A/B 反馈分频（÷8/÷10，规划改可编程 N）** | [`analog/pll/divider/`](../../analog/pll/divider/README.md) | [pll_feedback_data_dividers.md](../design/pll_feedback_data_dividers.md) | [`div_ab_5g_v2_pdk`](../../analog/pll/divider/layout/variants/div_ab_5g_v2_pdk/summary.json) |
| **5G 可编程 PLL 核心（LF / PFD / CP）+ 监控** | `analog/pll/{loop_filter,pfd,cp}/`, `analog/common/monitor/` | [pll_loop.md](../design/pll_loop.md) · [monitor.md](../design/monitor.md) | [`lf/prog_5g_pdk`](../../analog/pll/loop_filter/layout/variants/prog_5g_pdk/summary.json) · [`pfd/prog_5g_pdk`](../../analog/pll/pfd/layout/variants/prog_5g_pdk/summary.json) · [`cp/v5_prog_pdk`](../../analog/pll/cp/layout/variants/v5_prog_pdk/summary.json) · [`pll_mon_5g_pdk`](../../analog/common/monitor/layout/variants/pll_mon_5g_pdk/summary.json) |
| **5G 可切换低抖动 SSPD** | [`analog/pll/sspd/`](../../analog/pll/sspd/README.md) | [SSPD 签核摘要](../../results/analog/pll/sspd_5g_20261127/summary.json) | [`sspd_5g_pdk`](../../analog/pll/sspd/layout/variants/sspd_5g_pdk/summary.json) |
| **`r5` CML→CMOS（时钟组宏）** | `analog/common/cml_to_cmos/` | [clock_receiver.md](../design/clock_receiver.md) | [`r5_pdk`](../../analog/common/cml_to_cmos/layout/variants/r5_pdk/README.md) |
| **HV18 Kelvin LDO & BIAS v2** | [`analog/ldo/`](../../analog/ldo/README.md), [`analog/bias/`](../../analog/bias/README.md) | [ldo_v2.md](../design/ldo_v2.md) · [bias_v2.md](../design/bias_v2.md) | [`v2_cur_kelvin_pdk`](../../analog/ldo/layout/variants/v2_cur_kelvin_pdk/README.md) · [`bias/v2_pdk`](../../analog/bias/layout/variants/v2_pdk/README.md) |
| **5G TX CMOS/SST（v5 400 mVppd / v6 R2 全摆幅）** | [`analog/tx/sst/`](../../analog/tx/README.md) | [tx_sst_v4.md](../design/tx_sst_v4.md) · [TX v6 报告](../../results/preview_20261127/tx_v6_fullswing_signoff_20261129.md) | [`v5_pdk`](../../analog/tx/sst/layout/variants/v5_pdk/summary.json) · [`v6_r2_pdk`](../../analog/tx/sst/layout/variants/v6_r2_pdk/unified_r2_summary.json) · [`v6_pdk`](../../analog/tx/sst/layout/variants/v6_pdk/summary.json) |
| **5G RX CMOS 顶层（W3 CTLE + PI v4 + 5G Slicer）** | [`analog/rx/cmos_rx/`](../../analog/rx/README.md) | [rx_cmos_v2.md](../design/rx_cmos_v2.md) | [`rx_top_5g_pdk`](../../analog/rx/cmos_rx/layout/variants/rx_top_5g_pdk/summary.json) · [`ctle_shunt_5g_w3_pdk`](../../analog/rx/cmos_rx/layout/variants/ctle_shunt_5g_w3_pdk/summary.json) · [`v5g_4ph_v4_pdk`](../../analog/rx/cmos_rx/layout/variants/v5g_4ph_v4_pdk/summary.json) · [`slicer_5g_pdk`](../../analog/rx/cmos_rx/layout/variants/slicer_5g_pdk/summary.json) |
| **5G 定制高速 I/O + 2 kV ESD + `openEMS` T-Coil** | `analog/io/hs_5g/` | [HS I/O 签核报告](../../results/preview_20261127/hs_io_esd_tcoil_signoff_20261129.md) | [`hs_io_5g_pdk`](../../analog/io/hs_5g/layout/variants/hs_io_5g_pdk/summary.json) |
| **5G 32-bit 端口协同数字顶层 `v4p1`** | `digital/pnr/rtl_v4_32b/`（[`digital/`](../../digital/README.md)） | [digital_top_v3.md](../design/digital_top_v3.md) · [5G v2 签核台账](../../results/catalog/serdes_5g_signoff_20261128.json) | [`hd_pnr_v4p1_5g_coopt`](../../digital/pnr/variants/hd_pnr_v4p1_5g_coopt/serdes_digital_top_v4/summary.json) |
| **5G Plan-C v2 全片装配（14 宏）与低 ESR 去耦** | [build_chip_top_5g_pdk.py](../../verification/layout/build_chip_top_5g_pdk.py) · [decap_5g_tiles_v2.py](../../verification/layout/decap_5g_tiles_v2.py) · [analyze_chip_5g_ir_em.py](../../verification/layout/analyze_chip_5g_ir_em.py) | [chip_floorplan_20261123.md 第 14 节](../layout/chip_floorplan_20261123.md#14-50-gbs-plan-c-v2-架构升级电磁低-esr-pdn-加固与多预算-var-全片签核2026-11-28) | [serdes_5g_signoff_20261128.json](../../results/catalog/serdes_5g_signoff_20261128.json) |
| **5G SerDes v3 全片装配（20 宏，全摆幅 + HS I/O）** | [build_chip_top_5g_v3_pdk.py](../../verification/layout/build_chip_top_5g_v3_pdk.py) · [analyze_chip_5g_v3_ir_em.py](../../verification/layout/analyze_chip_5g_v3_ir_em.py) · [plot_chip_top_5g_v3_pdk.py](../../verification/layout/plot_chip_top_5g_v3_pdk.py) | [当前状态](../status/current.md) | [serdes_5g_v3_signoff_20261129.json](../../results/catalog/serdes_5g_v3_signoff_20261129.json) |
| **【并行实验分支】QFN-48 测试片模拟前端 & Padring** | `analog/io/aux_5g/`, `analog/io/padring_5g/` | [测试片报告](../../results/preview_20261127/serdes_5g_testchip_qfn48_signoff_20261130.md) | [`aux_5g_pdk`](../../analog/io/aux_5g/layout/variants/aux_5g_pdk/summary.json) · [`padring_5g_pdk`](../../analog/io/padring_5g/layout/variants/padring_5g_pdk/summary.json) |
| **【并行实验分支】测试片数字 `v4p2_testchip` & 69 宏全片** | `digital/pnr/rtl_v4p2_testchip/` · [run_v4p2_testchip_pnr.py](../../digital/pnr/run_v4p2_testchip_pnr.py) · [build_chip_top_5g_testchip_pdk.py](../../verification/layout/build_chip_top_5g_testchip_pdk.py) | [测试片报告](../../results/preview_20261127/serdes_5g_testchip_qfn48_signoff_20261130.md) | [`hd_pnr_v4p2_testchip`](../../digital/pnr/variants/hd_pnr_v4p2_testchip/serdes_digital_top_v4_testchip/summary.json) · [serdes_5g_testchip_signoff_20261130.json](../../results/catalog/serdes_5g_testchip_signoff_20261130.json) |
| **下一版路线（功耗/时钟/PCIe-USB/I/O）** | — | [next_iteration.md](../status/next_iteration.md) | — |

---

## 2. 4.0 Gb/s 无电感环振对照基线（`v1.0` / `full_v8`）模块导航

| 模块 | 源码目录 | 权威设计文档 | 签核物理版图 |
|---|---|---|---|
| **VCO r6 + PTAT & PLL v4 闭环** | [`analog/pll/`](../../analog/pll/README.md) | [pll_vco_r6_perf.md](../design/pll_vco_r6_perf.md) · [pll_vco_r6_ptat.md](../design/pll_vco_r6_ptat.md) · [pll_loop.md](../design/pll_loop.md) | [`sym9_clean`](../../analog/pll/vco/layout/variants/sym9_clean/README.md) · [`ptat_bias_pdk`](../../analog/pll/vco/layout/variants/ptat_bias_pdk/README.md) |
| **SAFF-TSPC ÷8（4G）** | [`analog/pll/divider/`](../../analog/pll/divider/README.md) | [pll_tspc_reclock_divider.md](../design/pll_tspc_reclock_divider.md) | [`saff_reclock_2g_pdk`](../../analog/pll/divider/layout/variants/saff_reclock_2g_pdk/README.md) · [`saff_reclock_2g_v2_pdk`](../../analog/pll/divider/layout/variants/saff_reclock_2g_v2_pdk/summary.json) |
| **HV18 LDO v2_cur & 慢尾滤波** | [`analog/ldo/`](../../analog/ldo/README.md) | [ldo_v2.md](../design/ldo_v2.md) | [`v2_cur_pdk`](../../analog/ldo/layout/variants/v2_cur_pdk/README.md) · [`bias_filter_r4_pdk`](../../analog/ldo/layout/variants/bias_filter_r4_pdk/README.md) |
| **TX SST v4.3 & RX CMOS v2.2** | `analog/tx/sst/`, `analog/rx/cmos_rx/` | [tx_sst_v4.md](../design/tx_sst_v4.md) · [rx_cmos_v2.md](../design/rx_cmos_v2.md) | [`tx/sst/v4_pdk`](../../analog/tx/sst/layout/variants/v4_pdk/README.md) · [`rx/cmos_rx/v2_pdk`](../../analog/rx/cmos_rx/layout/variants/v2_pdk/README.md) |
| **Digital Top v3.1 / v3.2** | `digital/pnr/rtl_v3/` | [digital_top_v3.md](../design/digital_top_v3.md) | [`hd_pnr_v3_unified`](../../digital/pnr/variants/hd_pnr_v3_unified/serdes_digital_top_v3/summary.json) · [`hd_pnr_v3p2_cmos_rx`](../../digital/pnr/variants/hd_pnr_v3p2_cmos_rx/serdes_digital_top_v3/summary.json) |

---

## 3. 模块开发闭环与共享基础设施

![模块边界、模型规划和局部迭代](../figures/system/closure_workflow.png)

执行协议见[工作流](../status/workflow.md)。从器件可实现性与版图寄生，推进到模型、局部压力点、受影响接口与全角回归。源码与版本见[版本说明](revisions.md)和[主线工作修订](../../config/mainline_working_revision.toml)。

- **信道与监控**：[PCB 信道族 C0–C5](../design/channel_model.md) · [辅助监测](../design/monitor.md)
- **物理版图正式包与自动布线/摆位**：`src/serdes_flow/layout/`（[`pdk.py`](../../src/serdes_flow/layout/pdk.py) · [`runner.py`](../../src/serdes_flow/layout/runner.py) · [`precheck.py`](../../src/serdes_flow/layout/precheck.py) · [`cmp_fill.py`](../../src/serdes_flow/layout/cmp_fill.py) · [`audit.py`](../../src/serdes_flow/layout/audit.py)）· [版图总入口](../layout/README.md) · [VCO 版图规范](../layout/vco_sym9_layout_lessons.md) · [`route_manhattan.py`](../../verification/layout/route_manhattan.py) · [`floorplan_opt.py`](../../verification/layout/floorplan_opt.py)
- **环境诊断、工程技能与模板迁移**：[`src/serdes_flow/doctor.py`](../../src/serdes_flow/doctor.py) · [`src/serdes_flow/project.py`](../../src/serdes_flow/project.py) · [`.agents/skills/`](../../.agents/skills/README.md)（7 项 SKY130A 工程技能）· [开源芯片工程模板与迁移手册](template_playbook.md)
- **验证方法与优化工具**：[验证文档总入口](../verification/README.md) · [测量约定](../verification/measurement_conventions.md) · [PVT 覆盖](../verification/pvt_coverage.md) · [统计与 MC](../verification/statistics.md) · [$g_m/I_D$ 与多目标优化](../verification/optimization_toolkit.md)
- **结果与退役存证**：[results/catalog/README.md](../../results/catalog/README.md)（早期全 CML 演进与历史文档归档在 git 历史 `v1.0` / `b10e989`）
