---
name: tia-plc
description: 西门子 TIA Portal（博途）PLC 程序开发与调试：SCL/梯形图、运动控制、建 TIA 工程、Openness/MCP 自动化、PLCSIM 下载、HMI/WinCC 画面，以及排查"编译通过但设备不动"。
---

# TIA PLC 编程助手 —— 经验 / 规则 / 限制（可复用）

这是 TIA/PLC 相关的全部硬知识（TIA-Openness-Bridge + PLC-Assistant 两代项目合并）。开工前先读，别重新踩坑。

> **路径说明**：本文（及 `scripts/README.md`）中出现的 `D:\DeepSeek\TIA-Skill\...`、`D:\Program Files\Siemens\...` 等绝对路径，均为**原机环境快照**（环境事实记录），不是本技能包的运行依赖。换机/投稿时请按 `SKILL.md` 的占位符约定替换：`<TIA_SKILL>`=原项目根、`<SKILL_DIR>`=本包安装目录、`<USER_HOME>`=用户主目录；TIA 安装路径按实际版本改。纯算法脚本（lint/render/检查）不依赖这些路径，开箱即用。
> 2026-11-13 更新：改正「TIA 开着就连不上」「OB 必须用 SCL 网络」两条过时结论；新增定时器铁律、PLCSIM Advanced 读写通道、密码 ≥10 字符。
> **2026-11-24 更正**：本文是旧 SKILL.md 的**历史全文**，不是 46 条规则清单——现役 46 条在 `references/hard-rules-46.md`（由总包规则库生成）。下文「新库 plc-assistant 为现役」「第 11 节 / `工作\交接.md` 为准」等表述已过期，只作经验参考。
> 2026-11-16 更新：**仿真启动权归用户**——仿真程序（PLCSIM）由他自己起；他没起时不许我自己起、也不主动提仿真，他起好了我才可以用（下载/在线监控/读值）。11-14 的"全自动起停"作废。
> 2026-11-30 更正：助手代码现役在 `<TIA_SKILL>\v5\plc-assistant\`（入口 `plc.py`，21+ 子命令）；旧 `D:\DeepSeek\TIA-Skill\plc-assistant\`（含 junction 说法）已不存在。
> 硬规则 **46 条**（`rules/builtin.json` 实测 46 条 / 46 个检查函数）、spec **12 个**（`specs/`）、仿真工况 **113 条**、门禁 **10 层**（`python plc.py gate` 逐层打印）。
> 早先的 `工作\交接.md` 已不存在；交接内容改由 `plc.py handoff` 现场生成"真机对照清单"（人工步骤 + 我的命令）。

## 路由表：什么时候读哪个文件

主文件只放**每次都要用**的东西（工作方式、环境事实、铁律、坑速查）。深入内容在同目录 `references/`，
**需要时再去读，别一次性全读**。

| 你要做的事 | 读这个 |
|---|---|
| 把程序弄进 PLCSIM、出卡、起/重启实例、时间加速 | `references/plcsim-download.md`（§15 §16） |
| PLCSIM 上电 `ShuttingDown`/`-52 IsEmpty`、证书/密码报错、卡生成失败 | `references/plcsim-failures.md`（§16.3–§16.7，只在出事时翻） |
| 在仿真里跑设备模型/回归用例（伺服、编码器、变频器、步进、多轴） | `references/sim-bench.md`（§19） |
| 调 MCP 工具、`plc.py sym`、做 Git/VCI 版本管理 | `references/tooling.md`（§12 §13 §14） |
| 用本地自建工具：帮助检索、LAD 出图、结构/SCL 检查、任务看板、工程清单 | `references/tools-local.md`（§17 §18 §20 §21） |
| 改 `plc-assistant` 代码 | `<TIA_SKILL>\v5\plc-assistant\README.md`（结构树）+ 各模块 docstring |
| 写/审 PLC 程序（安全、互锁、急停、模式） | `references/review.md` + `scripts/review_check.py` |
| Openness 崩了 / TIA 莫名死掉 / 要判断"到底改没改" / 调用太慢 | `references/openness-hardening.md`（面包屑定位、V21 已知炸弹、Fingerprint 变更检测、性能铁律） |

## 0. 用户是怎么工作的（优先级最高）

- **不要频繁打断确认**。能判断的直接做完再汇报；每做完一步就说这一步做了什么、结果如何。
- 只有四类才停下来等：①删除/覆盖用户已有文件 ②改系统（注册表/服务/电源/驱动/启动项）③花钱 ④需要用户物理操作。
- 产物一律放 `D:\DeepSeek\<项目>\`，分 `交付\`（成品）和 `工作\`（中间产物）；不要写到 C 盘工作区。
- **仿真由用户自己启动**（2026-11-16 定规）：**用户没起仿真程序时，不许我自己启动 PLCSIM / 开仿真实例**，
  也不主动提仿真话题；他已经起好了（PLCSIM 窗口/实例在），我才可以在这个实例上做下载、在线监控、读值。
  仍然不要抢用户正在用的工程——要改就用**副本**（`ConnectIsolated` 开独立实例）。
  注意 `plc.py tia` 与 DSH 的 MCP 是两条独立通道，别同时用。
- 用户要 **梯形图（LAD）** 时不要给 SCL；I/O 名称按图上中文名。

## 1. 三条长期目标（每次挑最该做的一件）

1. **能自己跑的循环**：给个主题 → 出题 → 写码 → 编译 → 审核 → 修 → 吐出成品工程。
2. **机器可查的硬规则**：审核不能只靠 LLM（会飘），要变成可判定的检查。
3. **用户可改的知识层**：模板库/规则库/厂内约定都是 md/json/txt，用户能自己加一条。

## 2. 环境事实

| 项 | 值 |
|---|---|
| TIA Portal | V21，Openness 在 `Portal V21\PublicAPI\V21\net48` |
| PLCSIM | V21（`C:\Program Files\Siemens\Automation\PLCSIM_V21`），授权 OK |
| MCP 服务器 | `<TIA_SKILL>\v5\mcp\runtime\v21\TiaMcpServer.exe`（v5 是现行基线；更早的 `D:\DeepSeek\TIA-Skill\mcp\...` 随搬盘已不存在） |
| CLI | `tia gen/patch/compile/export/import/describe/schema/prewarm/doctor`（**没有下载命令**） |
| MCP 工具 | 全量 **238** 个；默认只挂 65 个（lite），另 **173** 个用 `FindTools` + `CallTool(name, argumentsJson)` 调 |
| 释放工程 | `工作\bin\CloseProj.exe`（TIA 会一直占用工程） |
| **TIA 占用（2026-11-13 更正）** | 旧结论「TIA 一开着就完全连不上」**是错的**。实测：用户 TIA 开着（甚至开着同名工程）时，`ConnectIsolated` 和 `AttachToOpenProject(projectName=…)` 都能成功；`ListPortalProcessProjects` 也能列出 PID 与工程名。真正会挡人的只有**文件锁**：用户的 TIA 打开着某个工程时，那个工程文件夹无法改名/替换（`WinError 32`）。所以：读/编译可以并行做，**替换交付文件夹**要等用户关掉那个工程。 |
| 助手代码 | **现役**：`<TIA_SKILL>\v5\plc-assistant\`（Python，入口 `plc.py`，21+ 子命令；旧 `D:\DeepSeek\TIA-Skill\plc-assistant\` 已不存在）<br>**已归档**：SCL 时代的 `bridge\tia_agent\` 原目录已删，只在 `30_存档\存档_1…zip` 里 |
| 本地自建工具 | 全在 `D:\DeepSeek\TIA-Skill\bridge\tools\`，说明见同目录 `README.md`：帮助检索 `docsearch/search.py`（§17）· LAD 出图 `lad/lad_render.py`（§18）· LAD 结构自检 `lad/lad_lint.py` · SCL 静态检查 `scl/scl_lint.py`（§21）· 写点分析 `scl/write_points.py` · 四步法刷块 `scl/update_blocks.py`、`scl/rebuild.py` · 网卡快照 `net/ip_snapshot.py`（§6.9）· 任务看板 `tasks/task.py`（§20）· 工程清单 `docs/export_report.py` · 工程级 git diff `git/vci_export.py` |

## 3. 标准流程

```
需求 → 可行性闸门（I/O 够不够、有没有冲突）
     → 规格（地址表无重复 + 10 项必填 + 歧义当场决定并写依据）
     → 架构（每步归属唯一）
     → 编码（SCL 或 LAD）
     → 静态检查（现役库 46 条规则；旧库 29 条）
     → TIA 实编译（必须 errors=0）
     → 审核（两遍独立取交集，只保留"设备不动"级别）
     → 定向修复（按规则给"改哪个字"的指令，不要只说错了）
     → 交付（程序 + 说明.md + I/O 点表）
```

## 4. 规则里最要命的几类（会让设备不动）

1. **状态机死循环/死步**：某步没有出口、或转移条件永远不成立。
2. **输出重复赋值**：同一线圈在多个步里 `:=`，TIA 会只认最后一次。
3. **TEMP 区做自锁/计时**：`VAR_TEMP` 每周期清零，自锁必须用 `VAR`（静态）或 M 位。
4. **定时器放 TEMP**：`TON_TIME` 实例必须是静态，否则永远到不了时间。
5. **FC 里存状态**：FC 没有实例 DB，状态必须进 DB 或 M。
6. **互锁写反**：`bEStopOK`、`bOverloadOK` 这类已取反的标志又被 `NOT`。
7. **完成标志不复位**：结束步自锁却不复位 → 第二轮一开始就把运行标志清掉（**实测踩过**）。
8. **单电控输出保持区间不足**：气缸/马达失电即复位，输出必须覆盖整个动作区间（如右行从出发保持到回原点），只在一步给电会中途弹回（**实测踩过**）。
9. **改块不走四步法**：`GenerateBlocksFromExternalSource` 是从项目里存的那份源文本再生成，
   只删块、或只重导源，**块都不会真的更新而编译照样 0 error**。改块一律走
   `scripts/update_blocks.py`（四步 + 读侧/写侧两道哈希闸），别手搓。读侧闸会给"项目被 TIA 里手改过"直接
   退出码 3 拒写；确认是自己改的加 `--force`，第一次接入加 `--no-hash-check`。

## 5. SCL 语义（和通用语言不同的地方）

- 扫描周期执行；`VAR_TEMP` 每周期清零；FB 需要实例 DB；FC 无实例 DB。
- 优化 DB 必须符号访问；位地址 `.0~.7`；没有隐式类型转换。
- 定时器/边沿检测都是 FB 实例，要静态存储。
- 生成后必须补 **OB 调用**，否则下载后一个周期都不执行（**实测踩过**）。
- 文件必须 **UTF-8 with BOM**，否则 TIA 按 GBK 读，中文注释全乱码（**实测踩过**）。

## 6. 梯形图（LAD）铁律

- 用 **`.s7dcl` + `.s7res`** 双文件，**都 UTF-8 with BOM**；`.s7res` **只能写 `zh-CN`**（带 `en-US` 会被拒）。
- 标题/注释必须走 `MLC_*` 引用（写进 `.s7res`），不能内联中文。
- **LAD 不能用 `%I0.0` 绝对地址**，必须先建 PLC 标签表，用符号名 `"高料位1"`。
- 元件：`Contact / I_Contact（常闭）/ Coil / S_Coil / R_Coil / P_Trig`；并联用 `wire#w1` 结点。
- 状态机写法：**步骤位 + S/R 线圈**（转移条件满足 → `S 下一步` + `R 当前步`）。
- **每个输出用 S/R 组合**并显式声明「保持步骤集合」，别只写一个 `Coil`。
- 结束步必须**自复位**，启动步也要顺手 `R 结束步`。
- **OB 里的块调用用 LAD 调用框**（2026-11-13 定案）：`"DB_x"( pin := "tag", pin => "tag" )` ✅；结尾写成 `);` ❌ 会让 `ImportFromDocuments` **静默 Failure**（工程照样编译 0 错、主程序是空的，被用户抓到两次）。曾一度误判成「LAD 调块导不进去」而改用 SCL 网络，其实是分号问题。导入后必须把 Main **再导出来**验内容。
- **主程序不能只放一个空调用框**（用户原话："没有添加映射啊，没办法实际操作"）：
  FB 要开 `VAR_INPUT` / `VAR_OUTPUT`，OB 里用梯形图调用并**逐引脚接到真实地址** ——
  `"DB_HeatLine"( Start := "开始", …, Valve1 => "阀1" )`。
  引脚映射表就是用户的操作界面；只有一个 `"DB"();` 的 OB，TIA 里打开什么都点不了。

## 6.5 带延时的转移：定时器必须"一转移一个"，用 `.Q` 触点驱动（2026-11-13 真机抓到）

```
❌ 同一步两条带延时出口共用一个 TON（大球/小球各一条）：
   第二条梯级每扫描把同一个定时器复位 → 永远到不了 1 秒 → 机器永久卡在那一步。
❌ 定时器后面直接跟线圈：TIA 方框 ENO 跟随 EN，线圈第一个扫描就动作，延时形同虚设。
✅ RUNG1: 触点们 → 定时_源_到_目标.TON(pt:=T#Xs)
   RUNG2: Contact(#定时_源_到_目标.Q) → S(目标步) · R(源步)
```

顺带一条**仿真器语义**：TIA 里方框每扫描都执行、`IN` 取能流，能流为 0 时定时器**复位**；
本地仿真若按"跳过不执行"处理，就会把这类 bug 藏住（这正是它潜伏 8 小时的原因）。

## 6.6 想"自己按按钮、读回输出"：必须 PLCSIM **Advanced** 实例

V21 标准版（Softbus）读不到，四条路全堵（实测）：Runtime API 注册实例 0；界面显示的 IP 102/4840
全不通；自带网页 8101 是 Blazor 无 REST；TIA 在线读值又必须先有监控表（MCP 只能建空表）。

要用：PLCSIM 里把「默认实例类型」改成 **Advanced**（或新建时选 ADVANCED），通信模式
**TCP/IP 单适配器**（要先把所有实例断电才能改），实例 IP 与虚拟网卡
（`以太网 2` = Siemens PLCSIM Virtual Ethernet Adapter）同网段，TIA 下载时 PG/PC 接口选
**那块虚拟网卡**（不是 `PLCSIM` 软总线，否则报"所选择的接口无网络连接"）。
之后 `CreateInterface(实例名)` + `UpdateTagList` → 能读所有标签，**连 DB 里的步位和
`定时_xxx.ET/.Q/.IN` 都读得到** —— 排查"卡在哪一步、定时器有没有走"非常好用。

**千万别拿 `UnregisterInstance()` 收尾**：那不是断开，是把实例**注销/删除**（用户的程序白下载）。
只注销自己 `RegisterInstance` 建的实例。

## 6.7 机密配置数据密码：**至少 10 个字符**

`ProtectAllPlcConfigurationWithPassword` 对 8 位密码直接报「该密码至少需包含 10 个字符」
（2026-11-13 实测，`max11211A` 被拒 → 用 `max11211A2026`）。
设了密码的工程**首次下载到新设备**时，TIA 会要求确认一次这个密码（下载预览里点 `<输入密码>`）。

## 6.8 地址段：192.168.0.1–192.168.0.9 是实体 PLC 专用

本机约定（2026-11-13 用户规定）：实体 PLC 占 `192.168.0.1–.9`，**仿真不许配这段**；
虚拟网卡 `以太网 2` = `192.168.0.2`（别改）；仿真用 `.20` 起。

两处都要改，现在都能自动：
- **工程侧**：`plc_assistant/tia/plcip.py` → `DeviceItem.GetService<NetworkInterface>().Nodes[0].SetAttribute("Address", ip)`
  （构建流程已自动调用）。坑：V21 主程序集是 `Siemens.Engineering.Base.dll`；AssemblyResolve 要搜
  `PublicAPI\V21\net48` **和** `Portal V21\Bin\PublicAPI`（Contract.dll 只在后者）。
- **实例侧**：`PlcSim().set_ip("192.168.0.20")`（必须 STOP；改完等 1–2 秒端口才起）。

## 6.9 实体网卡 vs 仿真网卡的 IP 分工（2026-11-17 定规）

实体 PLC 在 `192.168.0.1–.9`，电脑侧**必须有一块网卡真的持有同网段地址**，
否则 TIA 能扫到设备（DCP 是二层广播，不需要 IP），但"转至在线/下载"报
**「无法到达所选择的在线目标」**——原因是 `192.168.0.0/24` 的路由被指到了仿真网卡。

| 网卡 | 配什么 | 为什么 |
|---|---|---|
| `以太网`（Realtek 实体网卡） | 静态 `192.168.0.10 / 255.255.255.0`，不设网关，**接口跃点 1** | 让 192.168.0.x 走真网线 |
| `以太网 2`（Siemens PLCSIM Virtual Ethernet Adapter） | `192.168.0.2/24`，**接口跃点 9000** | 留给仿真，但别抢路由 |

- 改完验证：`ping 192.168.0.1` 通 + `Test-NetConnection 192.168.0.1 -Port 102` 为 True。
- **用完仿真必须还原实体 IP**（用户规矩）：动网卡前 `python scripts/ip_snapshot.py save --tag 前`，
  收工 `restore`，再 `show` 核对"当前配置与快照一致"。快照存在 `work/net/ip_<时间>_<tag>.json`。
- 网卡 `Status=Disconnected / LinkSpeed=0 bps` 时，上面配得再对也没用——先查网线有没有插、PLC 有没有上电。

## 最容易把人绕晕的一条：PLCSIM 通信模式 ⇄ TIA 的 PG/PC 接口必须配套

| PLCSIM 全局通信模式 | TIA 里 PG/PC 接口要选 | 实例会不会落到网卡上 |
|---|---|---|
| **PLCSIM Softbus（默认）** | **`PLCSIM`** | 不会（不绑网卡，不占任何 IP） |
| **TCP/IP 单适配器** | **`Siemens PLCSIM Virtual Ethernet Adapter`**（= 本机「以太网 2」） | 会（实例有 IP，本机要同网段） |

配错的表现就是：**「连接伙伴未响应」/「所选择的接口无网络连接」/ 目标列表空**。
2026-11-13 晚连续踩了两次——把模式切成 TCP/IP 后，TIA 那边还留着虚拟网卡，或者反过来。

几条硬事实：
- **PLCSIM 一重启，全局模式会回到 Softbus**（不持久），而 TIA 里上次选的接口会留着 → 极易配错。
- Softbus 模式下实例**没有网络身份**，`Test-NetConnection <ip> -Port 102` 必然不通，**这不是故障**；
  用 `Get-NetTCPConnection -LocalPort 102` 看到的 `0.0.0.0:102` 监听者是 `s7oiehsx64`，也不是 PLC。
- **STANDARD 类型实例只走 Softbus，也不进 Runtime API**；要在 API 里看到实例（我自动读变量用），
  必须是 **ADVANCED** 类型 + TCP/IP 模式。
- 空实例（未组态）**不能"转至在线"**，必须先「下载」；下载走 DCP 按设备名找，不看 IP。
- 顺序永远是：`启动仿真 → 下载 → RUN → 转至在线`。

## 7. 建 TIA 工程的配方（含 S7-1200 G2）

```
ConnectIsolated()                       # 不抢用户的 TIA 实例
CreateProject(projectName, directoryPath)
AddDeviceWithFallback(preferredMlfb="6ES7214-1AH50-0XB0",
                      preferredVersion="V4.1", deviceName="PLC_1", family="S7-1200")
SaveProject()
PlcBuildAndImport(softwarePath="PLC_1", kind="tagtable", json=..., dryRun=False)   # 注意 dryRun！
ImportFromDocuments(... FB 的 .s7dcl ...)      # LAD 块
ImportPlcExternalSource + GenerateBlocksFromExternalSource(实例 DB 的 .scl)
ImportFromDocuments(... OB 的 .s7dcl ...)      # 必须在 FB 之后
CompileAndDiagnosePlc(softwarePath="PLC_1")    # 必须 errors=0
SaveProject()
```

要点：
- **G2 型号与版本**：1214C DC/DC/DC = `6ES7214-1AH50-0XB0` / **V4.1**（写 V4.7 会静默回落到 1211C）。
- **G2 的 OB 必须"优化块访问"**：SCL 外部源里设不了 → 用 `.s7dcl` 建 OB，头部 `S7_Optimized := "TRUE"`、`S7_PreferredLanguage := "LAD"`，网络内标 `{ S7_Language := "SCL" }` 写调用语句。
- **OB 接口不能小于 20 字节**（S7-1500/1200 都管）：`VAR_TEMP abTemp : Array[0..19] of Byte;`
- 块顺序：标签表 → LAD 块 → 实例 DB → OB（先定义后使用）。
- `PlcBuildAndImport` **默认 dryRun=true**，不传 `dryRun=false` 等于没导入。
- `CallTool` 的签名是 `CallTool(name, argumentsJson)`，参数要 JSON **字符串**。

## 8. 验证层次（从弱到强）

| 层 | 能发现 | 手段 |
|---|---|---|
| 编译 | 语法/类型 | `tia compile` |
| 规则 | 结构缺陷 | `python <TIA_SKILL>/v5/plc-assistant/plc.py check <spec.json>`（吃 spec，不是吃 .scl） |
| 仿真 | **动作时序、输出区间** | `python <TIA_SKILL>/v5/plc-assistant/plc.py sim <spec.json>`，或 `selftest` 里的三条路径断言 |
| 审核 | 逻辑缺陷 | 两遍独立审核取交集 |
| 人 | 需求理解 | 用户看图和说明 |

**编译通过 ≠ 能用。** 每交付一次都要问自己：有没有 OB、编码对不对、输出保持区间够不够、结束步复位了吗。

## 9. 常见坑速查

- TIA 一直占用工程 → 每次操作后 `CloseProj.exe`；`CreateProject/OpenProject` 遇到"belongs to the user"就改用 `ConnectIsolated` 或 `AttachToOpenProject`。
- `tia.cmd` 输出夹两段 banner → JSON 要从第一个 `{` 开始抠。
- `.s7dcl` 导入失败三种原因：无 BOM / 缺 `.s7res` / `.s7res` 里写了 `en-US`。
- LAD 导入报 `Tag "xxx" not defined` → 标签表没真导入（dryRun 没关）。
- PLCSIM 默认 `NetworkMode = Softbus`，外部连不上（ping/102 不通）；要外部读写需切 `TCPIPSingleAdapter` + 给实例 `SetIPSuite` + 给虚拟网卡配同网段 IP（**会改用户环境，动手前要说明并留回退**）。
- Openness 无界面模式下载会报 `No download route reaches target IP ... [no IP]`；**别硬碰**，让用户在 GUI 里「在线→启动仿真」。
- 生成 LAD 时 `.s7dcl` 与 `.s7res` 的名字必须和块名一致，外部源名字取自文件名。
- **Openness 的 `CreateFromFile` / `ExportAsDocuments` 传相对路径会静默失败**：报 `Error when calling method 'Create' of type '...PlcExternalSourceComposition'`，**没有内部异常**，极难查（2026-11-17 耗了一小时）。一律 `Path(...).resolve()` 传绝对路径。
- 批量"先全删完再一次全导入"会失效；**逐文件 删块→删源→重导** 才稳（`update_blocks.py` 已按这个顺序写）。
- TIA 按 F1 报「(0028:0000031) 该帮助在浏览器中无法打开」→ **`Siemens TIA Help Viewer Service` 被禁用了**（很多优化工具会把它一起禁掉）。修：`sc.exe config "Siemens TIA Help Viewer Service" start= demand` + `sc.exe start "Siemens TIA Help Viewer Service"`，正常后会监听 `127.0.0.1:5112`；脚本 `scripts/fix_help_service.ps1`。回滚 `start= disabled`。
- 下载卡在"无法到达所选择的在线目标"→ 先看 §6.9 的网卡分工，别急着怀疑 TIA。

## 10. 作业类交付格式

每份作业给三样东西：

1. **TIA 工程**（G2 1214C，LAD，编译 0 错误）
2. **`说明.md`**：题目要求 → 工序流程 → I/O 点表（图上中文名）→ 梯形图结构 → **逐点验证清单** → 图上没写清而按工艺补的项（要写明依据）
3. **源码**：`.s7dcl` + `.s7res`

写说明时把"我替你决定的地方"单列一节，别埋在正文里。

## 维护这个技能（改完自检）

```bash
python <SKILL_DIR>/evals/run_evals.py     # 触发用例覆盖粗筛
```

改了 `description` 就跑一遍：它拿描述里的关键词去对 12 条用例（8 条该触发 / 4 条不该），
掉到 12/12 以下说明描述缺词或太泛。这是**关键词粗筛**，不能替代真跑模型。
真跑过一次（子代理盲测，只给描述+12 条请求）也是 12/12 —— 两者结论一致。
