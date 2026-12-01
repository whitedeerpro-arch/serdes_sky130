# 芯片面积汇总（实测版图签核）

本页汇总各物理实现线的实测版图外框面积，数据均直接读取本机签核 `.mag`、`.def` 几何边界及 `results/catalog/` 固定台账；完整验证状态与采用口径统一见 [当前状态](../status/current.md)，片级摆位与 Plan-C v2 签核详见 [chip_floorplan_20261123.md 第 14 节](../layout/chip_floorplan_20261123.md#14-50-gbs-plan-c-v2-架构升级电磁低-esr-pdn-加固与多预算-var-全片签核2026-11-28)。

## 0. 全系实现线外框总览（截至 2026-11-30）

| 实现线 / 定位 | 顶层单元 | 外框 `W × H` (µm) | 面积 (mm²) | 宏数 / 去耦 | 固定签核台账 |
|---|---|---:|---:|---|---|
| **5G Plan-C v2（紧凑 400 mVppd 核心）** | `serdes_5g_top_pdk` (`v2_roomy`) | `936.0 × 684.0` | `0.6402` | 14 宏 · 139 块 v2 瓦片（`163.91 pF`） | [serdes_5g_signoff_20261128.json](../../results/catalog/serdes_5g_signoff_20261128.json) |
| **5G SerDes v3（全摆幅 + HS I/O 核心）** | `serdes_5g_top_v3_pdk` (`v3_fullswing_io`) | `1032.0 × 684.0` | `0.7059` | 20 宏 · 170 块 v2 瓦片（`200.91 + 28 = 228.91 pF`） | [serdes_5g_v3_signoff_20261129.json](../../results/catalog/serdes_5g_v3_signoff_20261129.json) |
| **【并行实验分支，非主线】QFN-48 测试片** | `serdes_5g_testchip_pdk` | `1634.0 × 1259.0`（核心 `1064.0 × 684.0`） | `2.0572`（核心 `0.7278`） | 69 宏（含 48 焊盘 + 封环）· 155 块瓦片（整片 `252.54 pF`） | [serdes_5g_testchip_signoff_20261130.json](../../results/catalog/serdes_5g_testchip_signoff_20261130.json) |
| **4G 环振对照基线（无电感核心）** | `serdes_4g_top_pdk` (`v1.0` / `full_v8`) | `845.4 × 601.4` | `0.5084` | 20 实装宏（21 规划实例）· 208 块瓦片（`245.2 pF`） | [chip_physical_audit_20261126.json](../../results/catalog/chip_physical_audit_20261126.json) |

---

## 1. 紧凑 400 mVppd 核心基线：5.0 Gb/s Plan-C v2（`serdes_5g_top_pdk`，`v2_roomy`）实测面积

核心尺寸 **`936.0 × 684.0 µm = 640,224.0 µm²（0.6402 mm²，AR = 1.37）`**；同面积对照 `v2_compact` 为 `936.0 × 650.0 µm = 0.6084 mm²`（127 块瓦片，`DEC_A` 减半，线圈 N/S 禁布 `45/60 µm`）。数据源见 [build_chip_top_5g_pdk.py](../../verification/layout/build_chip_top_5g_pdk.py) 与 [serdes_5g_signoff_20261128.json](../../results/catalog/serdes_5g_signoff_20261128.json)：

| 供电域 | 实例名 | 签核单元名 | 摆放后 `W × H` (µm) | 面积 (µm²) | 顶层去耦瓦片 / 电容（v2 实测 TT） |
|---|---|---|---:|---:|---:|
| `vdd_hv33` | `ldo_kelvin` | `serdes_pll_supply_hv18_v2_cur_pdk` | `312.52 × 121.42` | `37,946.18` | 4 HV33 + 8 经 `16.5 Ω` 阻尼 HV33（`9.53 pF`） |
| `vdd_q` | `lc_vco_oct` | `vco5g_lc_div2_oct_pdk`（护环修复版） | `372.50 × 266.00` | `99,085.00` | 24 Direct + 8 Damped（`42.14 pF`） |
| `vdd_q` | `lf_5g_prog` | `lf_5g_prog_pdk` | `94.80 × 62.70` | `5,943.96` | 同域共享 |
| `vdd_q` | `cp_5g_prog` | `cp_5g_prog_pdk` | `54.35 × 44.80` | `2,434.88` | 同域共享 |
| `vdd_q` | `sspd_5g` | `sspd_5g_pdk` | `63.70 × 52.49` | `3,343.61` | 同域共享 |
| `vdd_bias` | `bias_top_v2` | `serdes_bias_top_v2_pdk` | `176.53 × 152.26` | `26,878.46` | 2 Direct + 4 Damped（`7.12 pF`） |
| `vdd_a` | `clk_host_5g` | `serdes_5g_cml_clock_host` | `91.96 × 65.89` | `6,059.24` | 8 Direct + 16 Damped（`28.49 pF`） |
| `vdd_a` | `div_ab_5g_v2` | `pll_div_ab_5g_v2_pdk` | `23.00 × 160.42` | `3,689.66` | 同域共享 |
| `vdd_a` | `tx_qdiv2_5g` | `serdes_rx_qdiv2_8ph_5g_pdk` | `17.97 × 137.60` | `2,472.67` | 同域共享 |
| `vdd_a` | `pfd_5g_prog` | `pfd_5g_prog_pdk` | `39.57 × 29.98` | `1,186.31` | 同域共享 |
| `vdd_a` | `pll_mon_5g` | `pll_mon_5g_pdk`（v2） | `120.30 × 53.40` | `6,424.02` | 同域共享 |
| `vdd_tx` | `tx_sst_v5` | `serdes_tx_sst_top_pdk` | `169.58 × 256.80` | `43,548.14` | 4 Direct + 11 Damped（`17.49 pF`） |
| `vdd_rx` | `rx_top_5g` | `serdes_rx_cmos_top_5g_pdk` | `312.10 × 199.40` | `62,232.74` | 6 Direct + 16 Damped（`25.70 pF`） |
| `vdd_d` | `digital_v4` | `serdes_digital_top_v4` (`v4p1`) | `385.90 × 353.60` | `136,454.24` | 10 Direct + 18 Damped（`33.44 pF`，另宏内置 `88.93 pF`） |
| **有源宏合计（14 宏）** | — | **7 供电域** | — | **`437,699.11`**（`68.4%`） | — |
| **低 ESR v2 去耦阵（8 组）** | 139 块瓦片 | `20.8 × 17.2 µm`（54 Direct / 73 Damped / 4 HV33 / 8 阻尼 HV33） | — | **`60,210.80`**（`9.4%`） | 顶层 **`163.91 pF`** |
| **核心外框合计** | `serdes_5g_top_pdk` | 含双 P+ 隔离沟、电源环、通道与线圈禁布 | **`936.0 × 684.0`** | **`640,224.00`**（`0.6402 mm²`） | 宏 + 去耦总填充 **`77.8%`** |

v1 Plan-C（2026-11-26，13 宏、131 块 v1 瓦片、`0.6084 mm²`）的逐宏面积保留在 [2026-11-26 台账](../../results/catalog/serdes_5g_signoff_20261126.json) 与 git 历史。

---

## 2. 5.0 Gb/s SerDes v3（全摆幅 + HS I/O 核心）与并行实验性 QFN-48 测试片新增宏面积

两项后续装配均复用第 1 节已签核的 PLL/SSPD、LDO、BIAS、RX（含 PI v4）核心宏；以下仅列出新增或替换宏的实测尺寸（完整验证结果与边界见 [当前状态](../status/current.md)）：

- **5.0 Gb/s SerDes v3（`serdes_5g_top_v3_pdk`，[serdes_5g_v3_signoff_20261129.json](../../results/catalog/serdes_5g_v3_signoff_20261129.json)）**：核心 **`1032.0 × 684.0 µm = 0.7059 mm²`**（`AR = 1.51`，较 `v2_roomy` 面积 `+10.26%`、高度 `+0 µm`），核心有源宏占比 `67.0%`（`0.4729 mm²`）、I/O 与 ESD 占 `0.0627 mm²`、170 块低 ESR v2 去耦瓦片占 `10.4%`（`200.91 pF` + TX 内置 `28.0 pF` = `228.91 pF`）。
  - **一体化全摆幅 TX v6 R2（`serdes_tx_sst_top_v6_r2_pdk`）**：`273.38 × 265.81 µm = 72,667.1 µm²`（含 `6×1` `28 pF` 细长条 LDO `sst_vdrv_ldo_v6_strip_pdk` `262.0 × 46.0 µm`，较原版 `v6_pdk` 缩 `-29.0%`）；
  - **4× 5G 定制 HS I/O（`serdes_5g_hs_io_cell_pdk`）**：单引脚 `175.0 × 78.0 µm = 13,650.0 µm²`（`82 µm` GSSG 节距，南向 TX ⊥ 东向 RX 90° 正交）；
  - **2× 1.8 V 有源 RC BigFET ESD 钳位（`serdes_5g_esd_clamp_1v8_pdk`）**：单颗 `99.0 × 61.5 µm = 6,088.5 µm²`。
- **【并行实验分支，非主线替代】QFN-48 测试片（`serdes_5g_testchip_pdk`，[serdes_5g_testchip_signoff_20261130.json](../../results/catalog/serdes_5g_testchip_signoff_20261130.json)）**：整片 Die **`1634.0 × 1259.0 µm = 2.0572 mm²`**（内核心 `1064.0 × 684.0 µm = 0.7278 mm²`，含 48 脚外圈与 `10.0 µm` M1–M5 封环），共 69 颗实装 PDK 宏与 155 块低 ESR v2 去耦瓦片（整片 `252.54 pF`）。
  - **测试片数字顶层 `v4p2_testchip`（`serdes_digital_top_v4_testchip`）**：`417.70 × 389.60 µm = 162,735.9 µm²`（`9,936` 标准单元，内置 `41.43 pF`）；
  - **辅助模拟前端 `aux_5g_pdk`**：`refclk_rx_250m_pdk` `66.0 × 49.0 µm = 3,234.0 µm²`、`atest_mux_5g_pdk` `78.0 × 51.6 µm = 4,024.8 µm²`；
  - **44× 定制 QFN-48 Padring（`padring_5g_pdk`）**：统一槽位 `78.0 × 140.0 µm = 10,920.0 µm²`（6 类单元，较官方 `sky130_ef_io` 外圈面积省 `-30.2%`），配 4× HS I/O 与 5× 1.8 V ESD 钳位。

---

## 3. 无电感对照基线：4.0 Gb/s 环振（`v1.0` / `full_v8`）规划外框

核心尺寸 **`845.4 × 601.4 µm = 508,423.6 µm²（0.5084 mm²，AR = 1.41）`**，按规划供电域汇总如下：

| 供电域 | 功能实例 | 数量 | 外框面积 (µm²) |
|---|---|---:|---:|
| `vdd_hv33` | HV18 LDO `v2_cur` | 1 | `37,958.68` |
| `vdd_q` | 环振 `r6`、尾偏置慢滤波、LF、CP、CP 偏置 | 5 | `28,068.51` |
| `vdd_bias` | BIAS v2、VCO PTAT 和本地 CML 偏置 | 3 | `37,805.02` |
| `vdd_a` | 四组 `r5` 接收器、SAFF-TSPC ÷8、PFD 和时钟偏置 | 7 | `9,631.46` |
| `vdd_tx` | TX SST 顶层 (`v4.3`) 和 TX 正交 ÷2 | 2 | `37,041.03` |
| `vdd_rx` | CMOS RX 顶层 (`v2.2`) 和 CTLE 偏置 | 2 | `47,955.91` |
| `vdd_d` | 数字顶层 `v3.1` | 1 | `103,931.94` |
| **功能实例合计** | | **21** | **`302,392.55`**（`59.5%`） |

`full_v8` 实装装配含 20 颗合并功能宏与 12 组共 208 块混合去耦瓦片（`8.0 µm` 极板，`245.2 pF`）；`v2_roomy` 与 `full_v8` 为纯核心（不含外圈 Padring），`v3` 在核心边缘集成 4× HS I/O 与 2× ESD 钳位，完整 48 脚 Padring 与封环目前在并行实验分支 `serdes_5g_testchip_pdk` 中验证，主线 Padring 收口状态见 [当前状态](../status/current.md)。
