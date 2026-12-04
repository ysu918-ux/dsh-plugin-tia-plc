# Openness 硬碰硬：崩溃定位、已知炸弹、变更检测、性能（2026-11-17 从西门子官方 AI 扩展提炼）

> 来源：Siemens 官方仓库 `siemens/tia-portal-ai-extensions`（MIT，32 个 Openness 开发技能，基于 TIA V21）
> 抓取日期 2026-11-17；原文见 <https://github.com/siemens/tia-portal-ai-extensions>
> 只在"Openness 调用出怪事"或"要判断改没改"时读这一篇。

## 22.1 崩溃定位：面包屑日志

Openness 走 **.NET Remoting over named pipe**。TIA 在服务端硬崩时，**客户端不会立刻收到异常**：IPC 静默，客户端卡住，只有**下一次**调用才抛 `CommunicationObjectFaultedException` / `RemotingException`。
→ **你看到报错的那次调用，几乎从来不是崩在半路的那个调用。**

正确做法（三条铁律）：

1. **追加写**（`File.AppendAllText`）。用 `WriteAllText` 会把崩溃现场覆盖成"崩溃后写的日志"。
2. **每次运行开始时清空**，避免上一次的残留混进来。
3. **每个可疑调用前后各写一条**：`BEFORE: <方法> on <对象类型> at <树路径>` / `RETURNED: <结果类型>`。

判读：找**最后一条没有配套 RETURNED 的 BEFORE** —— 那条就是真正的崩溃点；它之后的所有行都是"崩溃后写的"，不可信。

复现规则：**孤立的单次调用不算复现**。要先 `GetServiceInfos()`，再按返回顺序逐个 `GetService()`，再对每个服务对象 `GetAttributeInfos()` + `GetAttribute()`，保持完整遍历顺序——前序调用会预热 TIA 内部状态，跳过它可能"看起来正常"。

## 22.2 V21 已知炸弹（官方技能里写死的）

| 动作 | 症状 | 规避 |
|---|---|---|
| 对 `GetProcesses()` 拿到的句柄调 `TiaPortalProcess.Dispose()` | **把正在用的 TIA Portal 进程直接弄死** | 只 dispose 自己 `GetCurrentProcess()` / 自己 new 出来的句柄 |
| 后台线程用 STA 调 Openness | Attach/Open **无异常地永久挂住**（STA 没有消息泵，Remoting 握手卡死） | 后台/工作线程一律 **MTA** |
| 对驱动 `DeviceItem` 的服务对象调 `GetAttribute("IsBuiltIn")` | TIA 服务端崩（`NotSupportedException: Mapping error: Expected type 'System.String', but was 'System.Boolean'`） | 跳过该属性（映射器把它声明成 String，实际是 Bool） |
| 对 SINAMICS **G120C** 调 `GetAttributes(AttributeAccessOptions)` | V21 设备相关硬崩 | 改用按名字快照 `GetAttributes(names)`；**不要**推广到别的机型 |

**本仓库现状**：`scripts/update_blocks.py:266`、`scripts/vci_export.py:88`、`work/motion_sim/tools/fix_security.py:39` 都是自己 `TiaPortal(WithoutUserInterface)` 建的实例、dispose 自己的句柄 → **不踩第一条**。仍然不要改成"attach 已开实例再 dispose"。

## 22.3 变更检测：别只会"导出文本算 sha256"

Openness 没有 diff API，但有一组**便宜且精准**的服务，按问题选：

| 想知道 | 用什么 |
|---|---|
| 还是同一个对象吗 | `ObjectIdentifierProvider` —— 工程内稳定唯一 ID |
| 工程变了吗 | `ProjectBase.CreationTime` / `LastModified`（上次保存） |
| 某个对象变了吗 | 对象的 `CreationDate` / `ModifiedDate` |
| **PLC 程序变了吗** | `PlcChecksumProvider.Checksum` —— 编译后才非空，程序一改又变空 |
| Safety 变了吗 | `SafetySignatureProvider`（多个粒度 F 签名） |
| **块/UDT 的哪一部分变了** | `FingerprintProvider`：`CodeFingerprint` / `InterfaceFingerprint` / 属性 / 注释，分开给 |
| 谁在用 | `CrossReferenceService` |

用法要点：`GetService<T>()` 对不支持该服务的对象**会抛异常**，先判类型（例如只有 `PlcSoftware` 有 `PlcChecksumProvider`）；`Checksum == ""` 是**合法状态**（没编译过 / 改了没编译），不是错误。

→ **本仓库已落地**：`update_blocks.py` 的哈希闸原本是"导出 `.s7dcl` 再算 sha256"，现在前面加了一道快速通道——先读 `FingerprintProvider`（0.01 s/块，`update_blocks.py:121,139`），只对指纹变了的块做导出+哈希，配合 `block_hashes.json` 里的 `{hash, fp, src}` 判断"源码+工程都没变"就整文件跳过（SimBench 实测 36.7 s → 22.7 s）。注意**指纹必须在编译之后取**，否则 `Code/ProgramCode` 每次都变、通道永不触发（见 §21.2）。

## 22.4 性能：Openness 没有缓存

每一次方法调用、属性 get/set、集合索引 `[0]`，都是**跨进程 IPC + 序列化**。性能完全是应用自己的责任：

- 建自己的模型/缓存层，别在循环里反复导航对象链
- 批量读：`GetAttributes(names)` 一次拿一组，别一个个 `GetAttribute`
- 批量写：用 `ExclusiveAccess` 事务包起来
- 批量导入：**一个 XML 里放多个根对象**（例如多个文本列表合一个文件），比一事一文件快
- 第一次调用 Openness 函数会明显更慢（首次装配），别把它当成普遍耗时

## 22.5 导入选项（改接口时必看）

`PlcBlockComposition.Import(file, ImportOptions.None, SWImportOptions.???)`：

- `SWImportOptions.None = 0`
- `IgnoreStructuralChanges = 1` —— 结构变了、实例数据会丢也照样导（我们改 FB 接口后重导时对得上）
- `IgnoreMissingReferencedObjects = 2`

我们的 `update_blocks.py` 目前走"删块 + 删源 + 重导 + 生成"，绕开了这些选项；如果哪天要走"原地导入覆盖"，先看这里。

## 22.6 官方 32 个技能里我们还缺的（对照）

官方技能分类：基础/许可与防火墙/变更检测/性能与缓存/线程模型、会话与工程、工程对象、变量表、块、设备与硬件、在线与下载、安全（UMAC）、库与报警、工艺对象、全局库、软件单元、软件层级、Openness 测试、PLC 数据类型、Safety 管理、SIMATIC SD、崩溃诊断、对象树遍历、驱动对象/硬件与模块/参数/报文/网络与 DriveCliq/安全调试、DCC 图表、Add-In 脚手架、总览。

我们有对应内容的：块导入导出+哈希闸、变量表（`export_report.py` 部分）、UMAC（`fix_security.py` + 技能 §12）、PLC 数据类型（UDT 未纳入 VCI）、SIMATIC SD（`ExportAsDocuments`）、下载到 PLCSIM（§16）。
**完全没有的**：变更检测（本节补上）、线程模型、崩溃诊断（本节补上）、性能与缓存、全局库/主副本、Safety 管理、DriveCliq、DCC 图表、Add-In 脚手架、Openness 集成测试架构。

## 22.7 2026-11-17 外部对照新增的六条（GitHub + SIOS 论坛 + 官方 API 索引）

1. **know-how 保护块是单向的**：官方能力表是"导出 ✓ / 导入 ✗"。所以 VCI→git 会看到它的 diff，但**回灌不了**；
   流水线要显式标注"这一块只读"，别承诺"所有块都能重建"。
2. **防火墙白名单按"路径 + 文件哈希 + 修改日期"绑定**：换 venv / 升级 python / 重装同一个包都会重新弹窗；
   连续拒绝 3 次抛 `EngineeringSecurityException`。无人值守要先由管理员预置白名单，并在脚本开头做一次"许可预检"。
3. **UMAC 受保护工程要 preflight**：`UmacConfigurator.EngineeringFunctionRights.Any()` 为真时，写操作要"Modify Project via Openness API"权限，
   且只对 `ProjectOpenMode=primary` 生效。缺权限时应在最前面拒写，而不是跑到一半失败。
4. **批量写要包 `ExclusiveAccess`**：作用域内再嵌套一个会抛（可恢复），别的客户端占用时会超时；
   `Projects.Open(exclusive)` 会锁住服务端工程，别人打不开。本仓库现在**没用**（单实例单进程），但一旦并行就要补。
5. **硬件组态进 git 靠 AML 往返**：`ExportHardware` → `Hardware/<device>.aml` → `ImportHardware`（跨格式依赖要按轮重试）。
   这是目前唯一"有成熟做法"的硬件版本控制路线（heilingbrunner/tiaportal-mcp, MIT）。
6. **V21 起 LTS 三代兼容不再保证**：SimaticML 导出永远是"当前版本格式"，V21 只保证导入兼容 V18–V21；
   升级 TIA 大版本时必须重跑 `verify_roundtrip.py` 与 `rebuild.py`，别假设老卡还能用。

## 22.8 社区机制借鉴：编译检查 + 自动回滚 + 撤销代替确认弹窗（2026-11-23）

来源：社区 `Herzog-GmbH/herzog-tia-mcp`（TIA V21 MCP，AI agent 读写 PLC/HMI，带 compile check、automatic rollback、undo）。

核心思路：把"每步都弹确认"换成"**先自动编译校验 + 出错自动回滚 + 提供撤销**"——既少打断又更安全，
与本包"不要频繁打断确认"的原则一致。

落地建议（本包是技能包，**不含 MCP 服务端源码**，以下为改造指引，落实到对应的 MCP 服务端）：

1. **写操作先取基线**：写入前记录块 `Fingerprint`/`Checksum` + 导出 SD 快照；写入失败或编译报错时自动回到基线。
2. **确认分级**：可逆的写（改块/改 tag）走"执行 + 可撤销"；只有不可逆操作（删工程、下载到生产 PLC、改 Safety）才停下来等确认。
3. **复用现有机制**：回滚依赖 §22.3 的 `FingerprintProvider`/`PlcChecksumProvider` 与 §22.7 的 `ExclusiveAccess` 事务，别自己造快照格式。

> 注意：回滚/undo 是"降低风险"，不是"免验证"——交付前"编译 + 导出核对"的铁律不变。
