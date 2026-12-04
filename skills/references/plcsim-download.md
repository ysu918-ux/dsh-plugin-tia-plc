# PLCSIM 边界与存储卡法（§15–§16 拆出，2026-11-17）

> 本文件是 `SKILL.md` 的深入阅读部分，只在需要时读。主文件里的编号保持不变。
> 失败历史（§16.3–§16.7 那些撞墙过程）在 `plcsim-failures.md`，**只在真出错时才去翻**。

## 15. PLCSIM 自动化的边界（2026-11-14 实测，别再撞）

> 2026-11-16 起：**仿真实例只能由用户启动**。本节这些自动化手法，只在"用户已经把 PLCSIM 起好"之后用；
> 他没起时不许我自己起实例，也不主动提仿真。

已跑通的一半（前提：实例已由用户启动）：

| 动作 | 怎么做的 | 结果 |
|---|---|---|
| 建实例 | `RuntimeManager.RegisterInstance(ECPUType.CPU1200G2_Unspecified, "PLC_1")` | ✅ |
| 实例存活 | 必须留一个**常驻宿主进程**；进程一退实例就被回收（跨进程 attach 报 `-4 DoesNotExist`） | ✅ 用 `工作\_plcsim_daemon.py` |
| 切网络模式 | **全局** `mgr.NetworkMode`（`IInstance` 没有这个属性）；且要求**一个实例都没有**，否则 `-72 InstanceAlreadyRunning` | ✅ |
| 配 IP | `inst.SetIPSuite(0, SIPSuite4(ip, mask, "192.168.0.2"), True)`（实例级、STOP 下） | ✅ |
| 读写变量 | `UpdateTagList` → `ReadBool/WriteBool`（必须先 Update，否则 `-47 NotUpToDate`） | ✅（有程序之后才有标签） |

**卡住的一环：TIA 无界面下载到 PLCSIM**。两条路由都试了，两个不同的错：

| 配置 | 错误 | 说明 |
|---|---|---|
| 全局 Softbus + 实例无 IP | `连接到模块 PLC_1 失败`，Route: `PN/IE / PLCSIM [no IP]` | Softbus 下 TIA 找不到实例 |
| 全局 TCP/IP + 实例 192.168.0.20 | `No download route reaches target IP '192.168.0.20'`，还是 `PLCSIM [no IP]` | TIA 的 PG/PC 列表里**没有**带 IP 的 PLCSIM 路由 |

`CheckDownloadReadiness` 在 TCP/IP 模式下只回一条 `PLCSIM`（`pgPcAddresses` 为空）；
切换模式后**重启 TIA 实例也没用**（不是缓存问题）。而在切换之前，它曾列出过
`Siemens PLCSIM Virtual Ethernet Adapter`（同样 `pgPcAddresses` 为空）。

**结论**：Openness **无法**把"启动仿真"这一步做掉——这正是旧规矩存在的原因。
真要 100% 全自动，唯一可行的是**GUI 自动化**：启动 TIA 窗口 →UIAutomation 点
「在线 → 启动仿真」→ 处理弹窗。`tia/consent.py` 已经证明"按窗口矩形比例点自绘窗口"
这条路可行（授权弹窗就是这么点掉的），把它扩展成通用点击器即可。
**别再浪费时间试 Openness 下载到 PLCSIM。**

## 16. 存储卡方法（2026-11-14 实测，**取代第 15 节"只能 GUI 自动化"的结论**）

第 15 节说"Openness 无法把程序弄进 PLCSIM、只能 GUI 点"——**错了一半**。
真正的方法不是网络下载，而是**生成虚拟存储卡**，不需要任何 PG/PC 路由：

```
DownloadProvider.Download(DirectoryInfo, callback)   ← 注意是 DirectoryInfo 重载
回调里把 TargetForSoftwareSelections 选成 PlcSimulationAdvanced
→ 目录里生成 SIMATIC 存储卡（S7_JOB.S7S + SIMATIC.S7S + s7p.web.apps）
→ PLCSIM 实例启动时自己加载
```

**实测结果（本机 V21 + PLCSIM Advanced V8，Lamp8Rotate 的 1214C G2 副本）**：
生成这一步 **State=Success，74 个文件**，含真实块/DB（`OMSSTORE` 里 269 KB 的那块就是 FB）。
工具：现场用 csc 编译的 C# 小程序（下称 SimDownload 探针）。它是本机一次性工具，源码/可执行文件不随本技能包分发；需要时按 §16.1 的 API 方法与 §16.2 的编译要点在本机自建即可。

### 16.1 四个必须知道的 API 事实（都是踩出来的）

1. **`DownloadProvider` 挂在 CPU 的 `DeviceItem` 上，不在 `PlcSoftware` 上**。
   `plc.GetService<DownloadProvider>()` 返回 null 会让人误判成"没授权"。
   用 `--probe` 逐个对象试就知道（本机结果：只有 `DeviceItem:PLC_1` 有）。
2. 回调是**问答式**：`DownloadConfiguration` 只给 `Message` + `GetAttributeInfos()`（无 `ValueType`，
   类型从当前值或 `SupportedTypes` 推）。本机问 4 个：
   | 问题 | 属性 | 应答 |
   |---|---|---|
   | Download software to device | `CurrentSelection` = ConsistentBlocksDownloadSelections | ConsistentDownload（默认） |
   | Software for | `CurrentSelection` = TargetForSoftwareSelections | **PlcSimulationAdvanced**（默认 CPU，必须改） |
   | Download all alarm texts… | `CurrentSelection` = AlarmTextLibrariesDownloadSelections | ConsistentDownload |
   | PLC has no password for confidential… | 类型 `PlcMasterSecretPassword` | `((DownloadPasswordConfiguration)cfg).SetPassword(SecureString)` |
3. **必须先开** `PlcSimulationSettingsProvider.IsSimulationDuringBlockCompilationEnabled = true`，
   否则目标里没有 `PlcSimulationAdvanced` 这个选项。
4. 卡的落点是 `<PLCSIM 的 DefaultStoragePath>\<实例名>\SIMATIC_MC\`
   （本机 `DefaultStoragePath = C:\Users\Administrator\Documents\Siemens\Simatic\Simulation\Runtime\Persistence\`）。

### 16.2 两个 csc 编译坑（浪费了很久）

- **签名里不许出现 `IEngineeringService`**：它来自 `Contract.dll`（只在 `Portal V21\Bin\PublicAPI`，
  不在 `PublicAPI\V21\net48`）。泛型约束 `where T : class, IEngineeringService` 会让程序在 **Main 之前**
  就 `e0434352` 崩掉，且 `Exception.ToString()` 自己也崩、事件日志没有类型。
  解法：别写泛型助手，直接写 `GetDl()` / `GetSim()` 两个具体方法。
- **Console 重定向到文件是带缓冲的**，崩溃时日志全丢；调试期要 `AutoFlush = true`。

### 16.8 现状：什么时候能一次成、什么时候成不了

> 16.3–16.7 是失败史，已移到 `plcsim-failures.md`，别在这里找。

| 情况 | 结果 | 说明 |
|---|---|---|
| 从**已经能出卡**的工程复制出来的工程（如 `FioSort` → `SimBench`） | 74 个文件，实例能跑 | 今天整套（伺服/编码器/变频/步进/多轴 + 14 条用例）都是这么跑的 |
| 从零新建的 G2 / 经典 1200 工程 | 卡能生成，上电 `ShuttingDown`、`Run()` 报 `-52 IsEmpty` | V21 下 1200 全系硬件编译强制要"机密配置数据密码"，卡带保护，而 PLCSIM 没有给密码的入口 |
| S7-1500 | 卡**生成不出来** | 卡在"访问控制/密码"的硬件编译错误上 |

一句话：**能出卡的工程就复制它，别从零建**；从零建是死路（原因与四次失败的尝试见 `plcsim-failures.md`）。

### 16.9 出错了先看这里

| 症状 | 去哪看 |
|---|---|
| 上电立刻 `ShuttingDown`、`Run()` 报 `-52 IsEmpty` | `plcsim-failures.md` §16.3、§16.5（机密配置密码 / 证书死结） |
| 想改用 S7-1500 验证 | `plcsim-failures.md` §16.4（硬件编译挡在访问控制上） |
| `GoOnline` 报 `The device is not trusted… certificate` | `plcsim-failures.md` §16.6、§16.7（TLS 死结，四次尝试全失败） |
| 卡生成报 `硬件配置编译完成，但出现错误` | 先 `CompileHardware` 看那 2~3 条错，再对照 `plcsim-failures.md` §16.4 |
| 实例明明起了却读不到变量 | 这是另一类问题：`UpdateTagList` 没调、或块没更新（见 §19.4 与 `scripts/update_blocks.py` 的哈希闸） |
