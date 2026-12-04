# GitHub 官方技能补充要点（2026-11-22 核实）

> 来源：西门子官方仓库 `siemens/tia-portal-ai-extensions`（MIT，2026，TIA V21）32 个 Openness 技能，
> 以及 `eponce00/tiaopen-mcp`（Node + PowerShell 的 TIA Openness MCP）。
> 官方 README 明确：这些技能是"给 AI 客户端的指导/代码模式/模板，**不是可执行库、不连 TIA、不改工程、不替代官方手册**"，
> 例子基于 V21，个别条目注明"经验性"或"仍需实测"。本文件只记录对本地实战有直接用处且可核对的内容。
> 官方 32 技能完整目录见 `references/official-sources.md` §5。

## 一、线程模型：排查"无异常地永久挂住"（本地 §22.2 的官方细化）

本地 `openness-hardening.md` §22.2 已记"后台 STA 会挂住、要 MTA"。官方 `threading-and-concurrency` 技能给出完整规则和根因：

- **proxy 对象绑定到创建/附加 `TiaPortal` 实例的那个线程**。SDK 不做任何加锁。STA 线程上创建的对象，只能从同一 STA 线程访问；跨线程访问抛异常。
  - 修法是 **marshal 回属主线程**（dispatcher / synchronization context），不是在原线程盲目重试。官方明确："在同一错误线程上重试不会成功"。
- **后台/工作线程必须 MTA，根因是消息泵**：UI 线程默认 STA 且有 dispatcher 消息泵；后台线程设成 STA 则没有消息泵，Openness 用的 .NET Remoting 握手在等待消息泵时**静默停摆**（attach/open 卡死、无异常、无进度）。
  - 排查优先级：后台 Openness 线程在 attach/open 无限挂住 → 先怀疑"STA 无消息泵"，再看别的。
- **MTA 只加速你自己的编排，不会让 TIA 并行**：TIA Portal 无论多少线程/多少客户端，所有操作都严格串行执行。不要指望并发发 Openness 调用能提速；正确做法是围绕"串行"设计工作队列 + 批量读写，而不是对抗它。
- 控制台应用默认 MTA，WPF/WinForms UI 线程默认 STA——显式声明你的 Openness 会话跑在哪个 apartment。

→ 与本地经验对照：本地"MCP 服务端 Openness 调用排队过同一把闸"（CHANGELOG 2.7.4）正是这条"TIA 内部串行"的工程落实，方向一致。

## 二、SIMATIC SD（.s7dcl / .s7res）导入导出的几个硬规则

官方 `simatic-sd` 技能，与本地"S7DCL 导入导出核对"经验直接互补：

- **导出前先删旧文件**：`ExportAsDocuments` 在目标 `.s7dcl`/`.s7res` 已存在时会抛错，导出前先 `File.Delete`。
- **两个文件必须同目录**：`.s7res` 必须和 `.s7dcl` 在一起，否则导入失败。
- **pragma 与 NETWORK 必须紧邻**：`{ S7_Language := "LAD" }` 必须写在它对应 `NETWORK` 的**正上方一行**；块头 `S7_PreferredLanguage` 只是整块默认值。
  - 官方给的典型失败：`Unexpected input '{ S7_Language := "..." }'` = 插入新网络时 `StartLine` 落在 NETWORK 行而非 pragma 行，导致 pragma 与 NETWORK 被拆开 / 重复 pragma。
  - → 这从官方侧解释了本地踩过的"中文 S7_NetworkTitle / 标题注释导致导入失败"一类问题：改 SD 文本时，网络前面的 pragma 块不能被破坏。
- **SD 导入用对 API**：改 `.s7dcl` 用 `PlcBlockComposition.ImportFromDocuments(dir, name, ImportDocumentOptions.Override)`；**不要**用 `ExternalSources.CreateFromFile` + `GenerateBlocksFromSource` 处理 `.s7dcl`（那条路把它当纯 SCL 文本，结果错误）。
  - → 本地铁律"新建 FB/DB 走 SCL 外部源、改块走四步法"与此互补：**改现有块/网络的 SD 文本**用 ImportFromDocuments；**新建块**才用外部源 Generate。
- **语言从 RUNG 语法判别**：`RUNG wire#powerrail` / `RUNG wire#wN` → LAD；`RUNG 1` / `RUNG "DB.var"` → FBD；无 RUNG 但有内容 → SCL（**SCL 必须显式指定语言**，没有 RUNG 可供判别）。混合 LAD/FBD 判别为 null，须显式给。
- 已知限制：`File Content has some discrepancies` 多为缺 `END_RUNG`、RUNG 类型不匹配、RUNG 体内多余空行，或误删了 RUNG 内部的 `{ S7_Templates := "..." }` pragma（清理时只删 S7_Language，别用 `^\{.*\}$` 一把梭）。

## 三、SCL 导入前静态检查（来自 tiaopen-mcp 的 preflight_scl）

本地只有"UTF-8 with BOM"一条经验。外部开源项目 eponce00/tiaopen-mcp 中的 preflight-scl 脚本（属该项目资产，未随本包分发）给出一套可落地的前置静态检查思路：

1. **非 ASCII 扫描**：逐字符找 code point > 127，报出行号/列号和 `U+xxxx`，提示改用 ASCII 等价写法。根因是 TIA 导入时的编码损坏（本地已用 BOM 缓解，这层是双保险）。
2. **保留字作标识符**：只针对形如 `Name : Type` 的声明行（正则 `^\s*([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(?![=])`，刻意排除 `IN := ...` 这种形参/赋值形式），把标识符转大写后与 IEC/TIA 保留字表比对，命中即报错要求改名。
   - 保留字表覆盖：控制流（IF/THEN/ELSIF/ELSE/END_IF/CASE/OF/FOR/TO/BY/DO/WHILE/REPEAT/UNTIL/CONTINUE/EXIT/RETURN…）、逻辑运算符（AND/OR/XOR/NOT/MOD/DIV）、块声明（FUNCTION/FUNCTION_BLOCK/ORGANIZATION_BLOCK/TYPE/STRUCT/ARRAY…）、变量段（VAR/VAR_INPUT/VAR_OUTPUT/VAR_IN_OUT/VAR_TEMP/VAR_TEMP/VAR_STAT/END_VAR）、基本数据类型（BOOL/BYTE/WORD/DWORD/INT/DINT/REAL/LREAL/TIME/DATE/STRING/WCHAR…）。
   - 输出结构化 JSON（State/Errors/Warnings/Findings[Rule,Line,Column,Message]），有错退出码 1。

→ 这两条本地 `scripts/scl_lint.py` 早已实现（规则 12 非 ASCII 定位、规则 13 保留字标识符），2026-11-30 又补了规则 14（含非 ASCII 却缺 BOM → warn）。注意这与本地"中文块名用 BOM 写入"不冲突：块名/注释走符号与 `.s7res`，SCL 代码标识符本身应保持 ASCII。

## 四、官方 32 技能中本地未逐项展开的类别

需要时去官方仓库按名查阅：
`licensing-and-firewall`、`openness-testing`（实时集成测试架构）、`plc-safety-administration` / `safety-commissioning`（Fail-safe、安全校验和验收）、`global-library`（全局库/主副本遍历、放置、重命名）、`technology-objects`、`drive-*` 系列（Startdrive/参数/报文/DriveCliq）、`drive-control-charts`（DCC 图表）、`tia-addin-scaffold`（Add-In 脚手架）。
本地主业是"用 MCP/脚本操作 TIA 做 PLC 程序与排查"，以上按需查阅。
