# 问题登记与关闭条件

编号稳定，关闭时保留结论、日期和证据。**本表记录 2026-11-28 Plan-C v2 签核完成后尚未关闭的流片收口风险，不是执行队列**；任务排序与流片验收顺序见 [prelayout_plan.md](prelayout_plan.md)，当前验证数字统一见 [current.md](current.md)。

---

## 1. 当前开放项（5G Plan-C v2 与 4G `full_v8` 流片前收口）

| 编号 | 未关闭问题 / 关闭条件 | 关联模块与文档 |
|---|---|---|
| **I-TOP-01** | **片顶剩余接口、4G `icml` 修复、Padring/ESD 与全片 Netgen LVS**。**2026-11-28 5G v2 已关闭子项**：永久修复 5G `lc_vco_5g_oct_pdk` 父层 M4 护环跨越并经全片层级提取证明 `act0/vdd == VDD_Q != act0/vss == VSS`；已将 `ref_clk/pfd_rst_b/vco_code[0..3]/pll_locked/pll_mon` 与 14 路 PLL/SSPD 静态配置口接入 5G 顶层，且层级隔离门控升级为严格非 `None` 预期表（`vco_int=True`、`65/65` 连通、`50/50` 隔离）。**仍待关闭**：4G `full_v8` `BIAS/icml` 与四路 `r5/vbias` 短接、5G 剩余 LDO `enable`/TX-RX `rst_n` 顶层汇总、统一 Pad Map 合入 ESD/ERC 与独立片顶原理图全片 Netgen LVS | [5G v2 签核台账](../../results/catalog/serdes_5g_signoff_20261128.json) · [实装复核](../layout/chip_floorplan_20261123.md#10-实装金属与分析缺口复核2026-11-26) · [流片验收顺序](prelayout_plan.md#4-流片前验收顺序) |
| **I-TOP-02** | **片级带载 RCX、5G 端口重排与跨宏串扰**。提取 5G CMOS I/Q 时钟树（`ip/in/qp/qn` 正负腿各差 `30.4 µm` 且 I 支路独挂 `div_ab_5g_v2` `~34 fF` 引入 `4.25–7.43 ps` 正交偏斜）、5G 数字→RX PI 24 线（当前绕行 `11.435 mm`，含 8 根永 0 死线与 `~440 ps` 跨线偏斜，建议在 `rx_top_5g` 现有 `4,609 µm²` 空腔内置本地重定时+译码将总线压至 7 线 `< 3.2 mm`）、4G 八相时钟树、`CP→LF→VCO` 与高阻偏置的分段 R/via/互容；在同时切换的数字与 TX 负载下验证偏置扰动、相位误差、PI 码到达偏斜与字边界时序 | [PI 大频偏调研](../../results/preview_20261127/pi_cdr_large_ppm_research_20261128.md) · [实装复核](../layout/chip_floorplan_20261123.md#优先重排的端口) · [审计台账](../../results/catalog/chip_physical_audit_20261126.json) |
| **I-TOP-03** | **工艺密度 CMP 填充、天线规则与填充后 EM/PEX**。**2026-11-28 5G v2 已关闭子项**：完成同版实装几何 2D FVM 静态 IR/EM、**`Task 0 / RX-POWER-AUDIT` 闭合**（直测集成 `rx_top_5g_pdk` 真 CPEX 电流 `TT 40.08 mA / FF +85 °C 51.66 mA` 并定位旧版 `VDD_RX` `128%/133%` 与东 `VSS` `126%` 越限，经双 M4 跨桥 + `40 µm` `VDD_RX` M5 + `55.4 µm` `rx_top.vss` M5 零面积扩张加固后在全片 `84.93 / 113.05 mA` 真实电流下达成 **8/8 IR & 8/8 EM PASS**，`VDD_RX` EM `73%/80%`、`VSS(4pad)` `14.86/15 mV`）、8 域真分布 RC PDN 瞬态压降复算（`DEC_HV33` 16.5 Ω 实装阻尼消除 1.5 nH 反谐振、根除 P+ 护沟直流回流），以及 10 组 `openEMS` 3D FDTD 验证西北 `50 µm` 断环与 `61/72 µm` 线圈禁布。**仍待关闭**：4G M4/M5 与 5G M5 零覆盖窗口的真实 CMP 金属填充与天线规则（Antenna）检查、LC-VCO/CTLE 电感禁填框约束及填充后敏感网 PEX/EM 复验 | [PI v4 与功耗签核](../../results/preview_20261127/pi_v4_signoff_and_high_ppm_20261128.md) · [5G v2 签核台账](../../results/catalog/serdes_5g_signoff_20261128.json) · [IR/EM 复核](prelayout_plan.md#irem-修正与剩余验证) |
| **I-TOP-04** | **实际分频/控制下的全链冷启动联调与带延时 GLS**。使用实际反馈分频（5G `div_ab_5g_v2_pdk` / 4G 加固 SAFF-TSPC ÷8）、v2 PLL/SSPD 宏与生产数字顶层（`v4p1` / `v3`）完成从零上电自动粗搜、Type-II 捕获、SSPD 无缝交接与失锁回退、时钟停复与 TX→PCB→RX→CDR/FIFO 完整闭环，并在可用签核环境补齐 5G/4G 带延时 SDF 门级回归 | [当前状态](current.md) · [数字顶层](../design/digital_top_v3.md) |
| **I-TOP-05** | **局部极冷失配尾差、PI 大频偏/SSC 扩展与 4G 扩角收口**。**2026-11-28 5G PI 模拟与高 PPM 架构已关闭子项**：`v5g_4ph_v4_pdk` 完成 1:1 物理签核（`DRC=0/LVS=MATCH/M5=0%`）并合入 `rx_top_5g_pdk` 与 `serdes_5g_top_pdk`，真 CPEX 6/6 PVT（`TT 4.58 ps / INL 1.91 ps`）、3/3 动态高 PPM 跨象限旋转（`3906/6944 ppm` `≤ 19.87 ps`）及 24× 冷角 MC **`24/24` 锁相 0 翻转、`std = 6.09 ps`（`-6.6×`）、`p95 = 25.56 ps < 30 ps`、极值 `30.51 ps`（`-6.0×`，较 v3 `182.9 ps` 收口）**；`iverilog` 闭环已独立证成 Tier-1（`±500 ppm` `≤ 10.15 ps`）与 Tier-2（`±1000 ppm` 冷启动 + PCIe `-5300 ppm / 33 kHz` SSC 注入 `11 ps` 真 CPEX INL 达 `847` 回绕、`0` 滑移、`max = 19.30 ps = 0.097 UI`）。**仍待关闭**：如需下一版实装生产数字支持 `±1000 ppm / PCIe SSC`，按 R3 路线将 Tier-1/Tier-2 RTL 合入下轮数字 PnR 并在 `rx_top` 空腔加本地锁存/译码；4G 参考基线保留历史对照（RX v2.2 45 角 CPEX 与加固 ÷8 提取冷 MC） | [PI v4 签核报告](../../results/preview_20261127/pi_v4_signoff_and_high_ppm_20261128.md) · [PI 大频偏调研](../../results/preview_20261127/pi_cdr_large_ppm_research_20261128.md) · [RX CMOS](../design/rx_cmos_v2.md) |
| **I-TOP-06** | **系统抖动预算、实装封装信道与首片 DFT/BER 验收**。将最终采用的 SSPD/Type-II 时钟、v2 PDN、Pad/ESD、封装与 PCB S 参数纳入同一抖动与误码预算，完成 45 PVT 功能门槛核对，并随 Pad Map 固化首片 DFT 最小入口（含 ≥42-bit 有效位计数 / 可选 SPI 控制口）与实验室 BER 验收口径 | [规格](../overview/spec.md) · [首片 DFT](prelayout_plan.md#首片-dft-最小测试入口) · [信道](../design/channel_model.md) |

---

## 2. 早期历史编号归档说明（`I-01` – `I-35`）

早期面向全 CML 原型登记的 `I-01` – `I-35` 问题均已由 CMOS/SST TX & RX、5G LC-PLL/32-bit 数字宏演进替代、在模块边界闭合，或并入上表 `I-TOP-01` – `I-TOP-06` 跟踪；完整历史原文保留在 git 历史（标签 `v1.0` / 提交 `b10e989`）。
