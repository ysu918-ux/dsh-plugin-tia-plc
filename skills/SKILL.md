---
name: tia-plc
version: 1.2.3
description: 西门子 TIA Portal（博途）PLC 程序开发与调试：SCL/梯形图、运动控制、建 TIA 工程、Openness/MCP 自动化、PLCSIM 下载、HMI/WinCC 画面，以及排查"编译通过但设备不动"。
---

# TIA Portal 助手 —— 经验 / 规则 / 限制（可复用）

这是 TIA/PLC 相关的硬知识与工具集（TIA-Openness-Bridge + PLC-Assistant 两代项目合并，2026-11 实测整理；现行冻结基线在 `<TIA_SKILL>\v5`）。**开工前先读本文件的铁律速查，别重新踩坑。**

知识与工具都在包内：详细知识在 `references/`，可执行工具在 `scripts/`；脚本里的路径默认值一律运行时探测（`TIA_PORTAL_DIR` → 常见安装位置 → 同级目录），不写死盘符。

## 使用原则（优先级最高）

- **不要频繁打断确认**。能判断的直接做完再汇报；每做完一步说明做了什么、结果如何。
- 只有四类停下来等：①删除/覆盖用户已有文件 ②改系统（注册表/服务/电源/驱动/启动项/网卡）③花钱 ④需要用户物理操作。
- **仿真由用户自己启动**：用户没起 PLCSIM 时不许自己启动、也不主动提仿真；用户起好了（实例在）才做下载/在线/读值。不要抢用户正在用的工程——要改就开副本（`ConnectIsolated`）。
- 用户要 **梯形图（LAD）** 时不要给 SCL；I/O 名称按图上的中文名。
- 产物放项目的 `交付/` 与 `工作/` 两个目录，分开放成品与中间产物。

## 最要命的规则（会让设备不动，务必先扫一遍）

1. **编译通过 ≠ 能用**。每交付一次都问：有没有补 OB 调用、编码是不是 UTF-8 with BOM、输出保持区间够不够、结束步复位了没。必须导出真实源码核对（`ExportAsDocuments`），并如实告知"我这边没法真跑仿真，需实测"。
2. **状态机死循环/死步**：某步没出口、转移条件永远不成立。
3. **输出重复赋值**：同一线圈在多个步里赋值，TIA 只认最后一次。
4. **TEMP 区做自锁/计时**：`VAR_TEMP` 每周期清零，自锁/计时/状态必须进 DB 或 M，定时器实例必须是静态的。
5. **FC 里存状态**：FC 没有实例 DB，状态进 DB 或 M。
6. **完成标志不复位 / 单电控输出保持区间不足**：结束步自锁却不复位；气缸/马达必须覆盖整个动作区间。
7. **改块不走四步法**：`GenerateBlocksFromExternalSource` 会"编译照样 0 error 但块没更新"。改块走 `scripts/update_blocks.py`。
8. **LAD 铁律**：`.s7dcl`+`.s7res` 双文件都 UTF-8 with BOM；`.s7res` 只能写 `zh-CN`；标题/注释走 `MLC_*` 引用；不能用 `%I0.0` 绝对地址先建符号；OB 里的块调用用 LAD 调用框，结尾写 `);` 会静默导入失败（编译仍 0 错、主程序空）。导入后**必须把 Main 再导出核对**。官方补充：`.s7dcl` 里 `{ S7_Language }` pragma 必须紧邻 NETWORK 行、导出前先删旧文件、改现有块用 `ImportFromDocuments` 而非外部源——见 `references/github-official-findings.md` §二。
9. **Openness 传相对路径会静默失败**：`CreateFromFile`/`ExportAsDocuments` 一律传绝对路径（`Path(...).resolve()`）。
10. **带延时的转移：一转移一个定时器，用 `.Q` 触点驱动**；多个出口共用一个 TON 会永远到不了时间、机器卡死。
11. **指令时序/默认值先查手册再写**：通信（Modbus/自由口）、运动、工艺指令的 `REQ`/`EN`/`BUSY`/`DONE` 语义，以及背景 DB 静态变量（`MODE`、`LINE_PRE`、`PARITY`…）的默认值，**先查手册或随包官方例程，写下依据再动手**；查不到就明说「这是推测」，并先做一个能出观测值的试验。口诀：**异步指令每扫描调用一次，初始化指令只调一次；`Comm_Load.REQ` 是电平（保持到 DONE/ERROR），`Master.REQ` 是上升沿（一笔任务一个沿）**。详见 `references/pitfalls.md` 的 Modbus RTU 一节。

46 条硬规则的可读清单见 `references/hard-rules-46.md`（由总包规则库生成）；环境事实、踩坑记录与路由表见 `references/hard-rules.md`。官方权威出处（西门子官网手册入口、SIMATIC SD 官方定义、版本兼容口径）见 `references/official-sources.md`（2026-11-22 核实）。

## 双轴联动 / 画轨迹（标准写法）

一句话核心：**运动触发 / 换步 / 插补三层解耦，借 MC 指令自身行为和扫描顺序，不手动造边沿。**

- 结构：一个轴库 FB + 每轴一个实例 DB（X轴库/Y轴库），每个图形做独立 FC，Main 用"选择"变量切换。
- 两轴**共用一个"绝对定位"触发位**；换步靠"两轴完成位 → 步骤+1 并复位该位"放在步序网络后面。Done 在 Execute=0 时自动清零，天然是干净的 0→1，不要用 P_Trig/握手位/请求脉冲去手动造边沿。
- 每步都给两轴下 MoveAbsolute；目标没变的轴因"当前=目标"会立刻 Done，横段不会卡（不要"横段只动轴1"，那会破坏统一触发节奏）。
- 同时到达靠"直线插补(浮点数)"FC：每周期按实时位置算 `V_Y = |ΔY|/|ΔX| × V_X`，别写死比例。
- 圆/弧用角度步进：`X = R·sinθ + X起始`，`Y = R·cosθ + Y起始`（曲线插补 FC）。S 形 = 上右半圆(X半径+30) + 下左半圆(X半径−30)，X 半径符号决定鼓向。
- **加 1 的变量和判断的变量必须是同一个**（踩过 `%MD200角度` vs `%MD204 Tag_3` 不一致，导致停不下来绕圈）。
- 用户报"不动"时先要一个数：监控步数（如 `MW40`）停在几、哪个轴不动、真机还是 PLCSIM，不要猜。

完整推导、FC5 算法、S 形参数表、参考工程对照见 `references/dual-axis-motion.md`。

## 路径占位符说明

本包已从原项目剥离，正文/脚本中的路径占位符含义如下，在新机器上按需替换：
- `<TIA_SKILL>`：TIA-Skill 项目根目录。现行基线在 `v5\`（`bridge\` 工作区 + `mcp\` + `plc-assistant\` + `tia-portal-assistant\` 技能源），本包只分发技能目录本身。
- `<SKILL_DIR>`：本技能包安装目录。
- `<USER_HOME>`：当前用户主目录。
- `<mcpcli.py>`：连接 TIA MCP 的 stdio 客户端脚本（按现场方式准备）。

`references/` 与 `CHANGELOG.md` 里出现的 `工作\`、`交付\`、`work\motion_sim\`、`_legacy\` 等，是原项目现场记录，保留原样供追溯，**不代表本包内存在这些目录**。
涉及 TIA 安装目录（如 `Portal V21\PublicAPI`）的路径为西门子标准安装位置，按实际版本修改。

## 深入内容路由表（按需去 references/ 读，别一次全读）

| 你要做的事 | 读这个 |
|---|---|
| 46 条硬规则清单（可读版） | `references/hard-rules-46.md` |
| 环境事实 / 踩坑记录 / 历史全文 | `references/hard-rules.md` |
| 双轴联动 / 画正方形菱形 S 形 / 直线插补 / 曲线插补 | `references/dual-axis-motion.md` |
| 真实踩坑记录（含双轴血泪 16 条） | `references/pitfalls.md` |
| 把程序弄进 PLCSIM、出卡、起/重启实例、时间加速 | `references/plcsim-download.md` |
| PLCSIM 上电 `-52 IsEmpty`、证书/密码报错、卡生成失败 | `references/plcsim-failures.md` |
| 仿真里跑设备模型/回归用例（伺服/编码器/变频/多轴） | `references/sim-bench.md` |
| 调 MCP 工具、`plc.py sym`、Git/VCI 版本管理 | `references/tooling.md` |
| 本地自建工具：帮助检索/LAD 出图/结构检查/任务看板 | `references/tools-local.md` + `scripts/README.md` |
| Openness 崩了 / 判断"到底改没改" / 调用太慢 | `references/openness-hardening.md` |
| 写/审 PLC 程序（安全、互锁、急停、模式） | `references/review.md` + `scripts/review_check.py` |
| 官方权威出处 / 手册入口 / SIMATIC SD 定义 / 版本兼容口径 | `references/official-sources.md` |
| 官方 GitHub 技能补充：线程模型 / SD 导入 pragma 规则 / SCL 导入前静态检查 | `references/github-official-findings.md` |
| VCI+Git 的 CI 工作流（导出→golden 断言→编译→受控导入） | `references/ci-git-workflow.md` |
| 改完 PLC 程序做架构回归（两轴独立库/速度变量/同时到达/步序/抓放料/BOM） | `tests/`（`python tests/run_golden.py`） |
| 套用标准 LAD 步序片段（回原/轴库/启动/目标/定时/抓放料/换步） | `references/lad-blueprints.md` |
| 投稿/打包前合规自检（单顶层/失效引用/绝对路径/版本/BOM） | `scripts/package_check.py`（`--zip` 可查包） |
| **中文技术必读手册（626 条西门子真实问答案例）** | `references/技术必读手册/案例库_索引.md`（按问题/关键词速查）→ 命中后读 `案例全文-*.md` 拿**最佳答案全文**；`内容概览.md` 是三本书的主题梳理。这 626 条已进自有语料索引，可直接 `python scripts/search_self.py 关键词` |


## 本地工具（scripts/，纯 Python + 少量 PowerShell，免付费插件）

按需执行，不必读进上下文。用法见 `scripts/README.md`。

- 帮助全文检索：`scripts/search.py`（把 TIA 安装目录下的帮助 zip 建 SQLite FTS5 索引后本地秒查；索引需在本机首次建）
- **自有语料检索（我这个工作区写过的块和踩过的坑）**：`scripts/build_self_index.py`（建库 → `work/tia_self.db`，按块切片，过不了 `s7dcl_lint` 的块不入库）、`scripts/search_self.py 关键词`（`--kind s7dcl|scl|md|all`、`--read N` 看完整块、`--json`）；改完代码或经验再跑一次建库
- **导入前闸（不必先导入就能查 .s7dcl 文本）**：`scripts/s7dcl_lint.py 块.s7dcl`（27 个码：编码 ENC、导入杀手 IMP、结构 SYN/STR、电气 ELE、语义 SEM、风格 STY、SCL 跳过；电气/语义那 9 个码与 `lad_lint.py` 共用 `lad_rules.py`、一律按 NETWORK 判；`--codes` 打码表；有 error 退出码 1；`--selftest` 是 11 项变异自检，改了解析器先跑它）
- LAD 渲染/检查/转 SCL：`scripts/lad_render.py`、`lad_lint.py`、`lad_to_scl.py`、`lad_fold.py`（`lad_lint`/`s7dcl_lint` 的电气语义规则共用 `scripts/lad_rules.py`，码一致、报告可合并）
- SCL 检查/刷块：`scripts/scl_lint.py`、`review_check.py`、`update_blocks.py`（四步法）、`rebuild.py`、`write_points.py`
- **编译诊断归并（回喂用）**：`scripts/compile_diag.py`（吃 TIA 编译结果 JSON 或报错文本/stdin → 按根因归并 + 给对策，写 `work/ledger.csv` 轮次账本；同一根因修一次，不要逐条改错）
  - `update_blocks.py` 写入前会自动快照被改的原有块到 `work/_undo/<时间戳>/`；改坏了用 `--undo` 回滚最近一次（`--undo-dir` 指定某次快照），无需手工重建。
- 网卡快照（改 IP 前后留回退）：`scripts/ip_snapshot.py`
- TIA 帮助服务修复：`scripts/fix_help_service.ps1`
- 任务看板/工程清单/git diff：`scripts/task.py`、`scripts/export_report.py`、`scripts/vci_export.py`、`scripts/verify_roundtrip.py`

注意：所有脚本的路径默认值均支持运行时自动探测（`TIA_PORTAL_DIR` / `TIA_BRIDGE_DIR` / `TIA_DOC_DB_DIR`），无需手动修改源码中的路径常量；纯算法脚本开箱即用。

## 验收清单

交付前逐条确认：
1. `CompileSoftware` 编译 0 错误 0 警告（`CompileAndDiagnosePlc` 抛 OpennessError 时以前者为准）。
2. `ExportAsDocuments` 导出真实源码，核对块调用、引脚映射、步序结构确已落地。
3. 有 OB1 且调用了功能块、逐引脚接到真实地址（不能只有一个空调用框）。
4. 文件 UTF-8 with BOM，`.s7res` 仅 `zh-CN`。
5. 如实声明：未跑真机/仿真验证的部分需用户实测。

## 模块化子技能与 v4 扩展能力

| 场景 | 子技能 / 工具入口 |
|---|---|
| LAD/SCL 规范与 LBC/LGF 标准库 | `skills/lad-scl-coding.md` · `scripts/scl_lint.py --styleguide` |
| 双轴运动控制与闭环物理仿真 | `skills/dual-axis-motion.md` |
| Openness / MCP / VCI 格式锁 / 形式化验证 | `skills/openness-mcp-vci.md` · `scripts/tia_manifest.py` |
| V90 / Startdrive 调试与 PLCSIM Adv V8 | `skills/drive-startdrive-v90.md` |
| 防幻觉硬门禁（改动即作废） | `scripts/verify_gate.py` |
| S7 语义决策与 IEC 61131-3 偏差清单 | `references/s7-decisions-deviations.md` |
