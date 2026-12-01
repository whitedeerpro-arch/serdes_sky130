# 开源模拟 / 混合信号芯片工程模板与迁移手册（After-Work 流程评估）

本文件将本项目在 SKY130A 5.0 Gb/s SerDes 全流程（电路 PVT/MC → 3D 全波 EM → 数字 PnR → 模拟/片顶物理版图 → 2D FVM IR/EM → 8/8 CMP Waffle Fill）中沉淀的工程底座、自动化门禁与避坑经验固化为**可跨机器迁移、可复用于下一颗芯片（PLL / ADC / PMIC / 新一代 SerDes）的标准模板**。

> 本文档只维护方法、架构分层与迁移步骤；SerDes 具体验证数字与基线状态统一见 [当前状态](../status/current.md) 与 [工作流](../status/workflow.md)。

---

## 1. 仓库分层：通用工程底座 vs 芯片业务层

将本仓库作为模板启动新项目时，按下表区分“原样保留的通用底座”与“按新芯片替换的业务层”：

| 层级 | 目录 / 文件 | 角色 | 迁移到新项目时 |
|---|---|---|---|
| **工程底座（直接复用）** | `src/serdes_flow/` | 仿真执行器（`spice`/`corners`/`mc`/`watch`/`audit`/`balance`/`gmid`/`opt`，`spice.read_raw` 原生支持复数 AC 二进制 raw）、统一路径与环境诊断（`project`/`doctor`）与物理签核正式包（`layout/{pdk,runner,precheck,cmp_fill,audit}`） | 保留（可按需重命名顶层包名） |
| **工程底座（直接复用）** | [`.agents/skills/`](../../.agents/skills/README.md) | **7 份** SKY130A 工程技能（新增 [`sky130-analog-sim-flow`](../../.agents/skills/sky130-analog-sim-flow/SKILL.md) 模拟仿真流 + 模拟版图五步法、片顶签核、去耦/PDN、RF I/O 与 ESD、OpenROAD 混合信号 PnR、openEMS 3D EM） | 保留；跨工艺迁移时仅替换工艺参数节 |
| **工程底座（直接复用）** | `verification/maintenance/` | 仓库卫生检查（`repository_hygiene.py`）、大波形/产物软链归档（`waveform_archive.py`） | 原样保留 |
| **工程底座（直接复用）** | `tests/`、`.github/workflows/repo-ci.yml` | 回归门禁骨架（文档断链 `test_doc_links.py`、仓库卫生、PDK/runner/precheck/CMP 单测、Skill Frontmatter 校验）与 GitHub Actions 轻量 CI | 保留框架，按新模块增补单测 |
| **环境配置（按机覆盖）** | `config/pdk.toml`、`config/tools.toml`、`config/local.toml.example` | 唯一 PDK 与 EDA 路径真源；本机差异写入 git-ignored `config/local.toml` 或环境变量 | 迁机时**零改追踪文件**，仅填 `config/local.toml` |
| **芯片业务层（按项目替换）** | `analog/`、`digital/`、`verification/layout/build_*.py`、`config/mainline_working_revision.toml`、`config/boundary_conditions.json` | 具体电路网表、参数化版图生成器、RTL/PnR 配置与项目修订台账 | 清空并按新芯片子系统重建 |
| **文档与台账骨架** | `AGENTS.md`、`docs/{README,status,overview,design,layout,verification}/`、`results/catalog/` | “每类信息只维护一处”的文档体系与机器可读签核 JSON 索引 | 保留目录结构与规则，清空旧项目正文 |

---

## 2. 跨机器 / 跨容器 5 分钟迁移流程

在任何新 Linux 工作站、云服务器或容器上拉取仓库后，按以下 4 步即可完成环境对齐与健康验收：

```bash
# 1. 安装 Python 3.12 依赖环境
uv sync

# 2. 若 PDK 或 EDA 路径与默认不同，复制本机覆盖模板（已加入 .gitignore，不污染 git）
cp config/local.toml.example config/local.toml
# 或直接通过环境变量覆盖：PDK_ROOT / PDK / MAGIC_BIN / MAGIC_BATCH_BIN / KLAYOUT_BIN / NGSPICE_BIN

# 3. 2 秒环境自检（检查 Python、SKY130A PDK、ngspice >=40、Magic、Netgen、KLayout、openEMS、磁盘余量）
uv run python -m serdes_flow.doctor

# 4. 跑通全仓门禁（单测 + 文档断链 + 仓库卫生 + 全仓版图签核审计）
uv run pytest -q
uv run python verification/maintenance/repository_hygiene.py audit
uv run python -m serdes_flow.layout.audit
```

**路径解析优先级（`src/serdes_flow/project.py` 与 `src/serdes_flow/layout/pdk.py` 共用同一套可移植链）**：
`环境变量` → `config/local.toml`（git-ignored）→ `config/pdk.toml` / `config/tools.toml`（路径存在时）→ `PATH` 自动探测（`shutil.which` / `~/.volare`）。当前活跃脚本已实现**零本机硬编码路径**；任何新脚本严禁硬编码 `/home/<user>/...` 或 `/opt/ngspice47/...` 绝对路径。

---

## 3. After-Work 全流程成熟度评估与避坑台账

基于本轮 4G/5G SerDes 与 QFN-48 测试片从架构到物理签核的真实跑通数据，对六大工程流做客观评估：

| 流程域 | 当前成熟度 | 核心自动化能力 | 实测踩坑与已固化的模板防线 |
|---|---|---|---|
| **1. 电路 PVT / MC / 尺寸设计** | **高（生产可用）** | `spice.py` 单线程/二进制 raw（含复数 AC 二进制 `spice.read_raw`）/跳过启动段、边界优先续跑、`watch`/`audit`、`gmid`+`opt`、`boundary_conditions.json` 负载签名校验（详见 [`sky130-analog-sim-flow`](../../.agents/skills/sky130-analog-sim-flow/SKILL.md)） | ① 禁止用系统旧版 ngspice（需 `>= 40`，已由 `doctor` 强制版本检查）；② 瞬态续跑必须传真实 `t_end`，防止 `timestep too small` 截断波形被误判通过 |
| **2. 3D 全波电磁（openEMS）** | **高（可复现）** | SKY130A BEOL 堆叠建模、电感/T-Coil/邻线互感 S 参数提取与网格收敛校验（见 `sky130-rf-em-openems` skill） | ① 闭环顶层地环会导致涡流偷 Q（须在电感外缘开断环槽并量化验证）；② 网格前先做 PEC 拓扑预检，避免隐式短路 |
| **3. 数字 RTL / OpenROAD PnR** | **中高（可复用）** | 端口协同朝向规划、OpenROAD PnR + OpenRCX + OpenSTA OCV 签核（见 `sky130-openroad-mixed-signal-pnr` skill） | ① 模拟/数字接口在 PnR 前锁定端口朝向与节距，可达成零跨线直连；② 跨机器需确认 OpenROAD 版本并在 `doctor` 中检查 |
| **4. 模拟宏 & 片顶物理版图** | **高（流程已收口）** | 五步模拟版图规范（`sky130-analog-layout`）、`serdes_flow.layout.{pdk,runner,precheck}`、秒级几何预检与 `--dump-drc` | ① Magic 批处理必须挂载 `stdin=DEVNULL` 且禁止在 shell 双引号 heredoc 里拼 Tcl 变量（`runner.run_magic` 已统一封装）；② 顶层严禁靠 `DRC=0` 代替层级 LVS，须做电源域连通+隔离双审计 |
| **5. PDN / IR-EM / CMP / 天线** | **高（8/8 实测闭环）** | 真实几何 2D FVM IR/EM、低 ESR 去耦模型、`cmp_fill`（`density`/`fill`/`antenna` + `--keepout-box` + `--poly-balance` + KLayout 3.8 s 层级合片） | ① 上游 SKY130A `generate_fill.py`/`check_density.py` 会因 `orig_clock`/`msgcat` 崩溃且默认 `sky130B`（`cmp_fill.py` 已原生无依赖绕过）；② Magic 单线程 `gds write` 合并 340 MB 全片会卡超时（已切 KLayout 秒级合片）；③ Magic `fillblock` 阻挡 `LI1+M1..M5` 但不阻挡底层 `FOM/POLY`，且 T-Coil/电感须用 `verify_fill_keepout_clean_klayout` 做零入侵审计；④ 密度审计用软链代替拷贝避免重复占盘；⑤ 含万级标准单元的全片平铺 `antennacheck` 易超时，应“数字走 OpenROAD `Ant=0` + 模拟/IO 分宏跑 `cmp_fill antenna`” |
| **6. 仓库治理 & Agent Skills** | **高（模板级）** | **7 份**结构化 [`.agents/skills/`](../../.agents/skills/README.md)、`test_doc_links.py`、`repository_hygiene.py`、`waveform_archive.py` + `/opt` 软链转存、`layout.audit`（全覆盖 90+ 宏与片顶，0 误报 WARN）与 GitHub Actions 轻量 CI（`.github/workflows/repo-ci.yml`） | ① 大产物（`.gds/.ext/.raw`）绝不入 git，定期软链转存或清理可再生调试中间文件；② 用单测与 CI 锁死“活跃脚本零硬编码本机路径”“所有文档链接有效”“Skill Frontmatter 合规” |

### 自动化落地与仍待推进项
- **已落地（2026-12-01）— GitHub Actions 轻量 CI（`.github/workflows/repo-ci.yml`）**：每次推送/PR 自动执行 `uv run pytest -q` + `repository_hygiene.py audit` + `serdes_flow.layout.audit`，阻断断链、本机硬编码路径与源码目录残留 `.ext`/`.log`。
- **仍值得在下一代项目中继续自动化的缺口 — 空白沟道自动收割（Whitespace Harvesting）**：在 Pad-Limited 测试片中，用最大空矩形（MER）脚本自动在空沟道补入 MOS+MIM 低 ESR 去耦瓦片，可同时提升片上去耦电容与原生 `FOM`/`POLY` 密度。

---

## 4. 以本仓库为模板启动一颗新芯片的 6 步清单

1. **克隆并切新仓库**：保留 `src/serdes_flow/`、`.agents/skills/`、`verification/maintenance/`、`config/{pdk,tools,local.toml.example}`、`tests/`、`docs/README.md`、`docs/status/workflow.md` 和本手册。
2. **对齐环境**：填写 `config/local.toml`，运行 `uv run python -m serdes_flow.doctor` 至 `FAIL=0`。
3. **重写项目契约**：更新 `AGENTS.md`、[`docs/overview/spec.md`](spec.md)（PVT/规格底线）、`config/mainline_working_revision.toml` 与 [`docs/status/current.md`](../status/current.md)。
4. **按子系统建目录**：每个模拟/射频子模块遵循 `analog/<subsys>/{spice,layout,tb,README.md}`，每个版图变体落在 `layout/variants/<rev>/` 并输出统一 `summary.json`（自动被 `serdes_flow.layout.audit` 纳管）。
5. **坚持先预检再签核**：宏与片顶脚本统一经 `serdes_flow.layout.runner` 调用 Magic/Netgen/KLayout，先跑 `precheck` 再跑 `drc(full)` + 严格层级 LVS + 2D FVM IR/EM + `cmp_fill`（附射频电感/T-Coil `--keepout-json` 与 `--poly-balance`）。
6. **定期轻装归档**：仅将最终签核基线 GDS、JSON 台账、PNG 报告与文档引用路径列入保留白名单，其余可再生调试 `.spice/.log/.ext/.raw` 定期清理，保持本地工作盘充足余量。
