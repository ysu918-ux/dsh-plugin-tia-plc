# MCP 直连 / plc.py sym / Git+VCI（§12–§14 拆出，2026-11-17）

> 本文件是 `SKILL.md` 的深入阅读部分，只在需要时读。主文件里的编号保持不变。

## 12. DSH 里直连 TIA MCP（2026-11-14 接入）

**状态**：已接通并验证。DSH 会话里现在直接挂着 **65 个** `mcp__tia__*` 工具，
另外 **173 个**隐藏工具用 `FindTools('想要什么')` → `CallTool(name, argumentsJson)` 调。
`Bootstrap` 实测返回 `ready=true / V21 / 65 of 238`。

**配置在哪**（改完要重启 DSH）：`C:\Users\Administrator\.dsh\profiles\desktop\cordis.patch.yml`

```yaml
- insert:                      # ← 新增条目**必须**放在 insert 下
    - id: mcp-tia
      name: "@deepseek-ai/dsh-mcp-client"
      config:
        serverName: tia
        transport: stdio
        command: '<TIA_SKILL>\v5\mcp\runtime\v21\TiaMcpServer.exe'
        args: ['--tia-portal-location', 'D:\Program Files\Siemens\Automation\Portal V21']
        cwd: '<TIA_SKILL>\v5\mcp'
        toolCallTimeoutMs: 900000
```

**两个坑（都踩过）**：
1. 裸写 `- id: xxx` 只是"覆盖已有条目"，**新增必须包在 `- insert:` 里**，否则被静默忽略（条目根本不出现，也不报错）。
2. 本机注册表**没有** `TIA_Opns\Path`，`--tia-portal-location` 必须显式传，否则找不到 TIA。
3. 改 `cordis.patch.yml` **会热加载**（rc.3 实测 4 秒内就把 `TiaMcpServer.exe` 拉起来了），不用重启。

**双通道争用（重要）**：DSH 的 MCP 进程 和 `plc.py` 里的 `plc_assistant/tia/mcp.py`
是**两个独立客户端**，各自连同一个 TIA。**别同时用**：我在 DSH 里连着时不要跑
`plc.py tia`，反之亦然。只读可以并行，写/编译/下载不要。

**173 个隐藏工具里最该记住的**：

| 想要什么 | 工具 | 备注 |
|---|---|---|
| 读实时值（S7:102） | `ReadPlcLiveValuesS7` / `SamplePlcLiveValuesS7` | 只吃**绝对地址**，且要求非优化 DB + CPU 允许 PUT/GET |
| 读实时值（OPC UA:4840） | `ReadPlcLiveValuesOpcUa` | 要 CPU 开 OPC UA 服务器（运行时授权） |
| **按符号名读优化块** | `plc.py sym`（S7CommPlus） | **这条是 MCP 补不了的**，见第 13 节 |
| CPU 运行模式 | `GetPlcRunStateS7` | Openness 读不到 RUN/STOP |
| 监控表实时值 | `MonitorWatchTableLiveS7` | 符号项会标 unresolved，用 sym 补 |
| **为什么这个变量不动** | `TraceTagCause`（离线）/ `TraceTagCauseLive`（在线把门控条件解析成地址读真值） | 排查"编译过了但设备不动"的第一招 |
| 下载前置检查 | `CheckDownloadReadiness` | 下载前必跑 |
| VCI 版本管理 | `CreateVersionControlWorkspace` → `ConnectProjectToWorkspace` → `SyncVersionControlWorkspace` → `GetVersionControlStatus` | 全自动映射整个工程，不用点 TIA |
| HMI 报警 | `EnsureUnifiedHmiDiscreteAlarm` | 空报警表是常见静默失败 |
| 画面排版 | `ApplyUnifiedHmiScreenDesignJson` | 一次放多个控件 |
| 读别人工程的 LAD | `DescribeBlockLogic` | 出梯级文本（`·` 串联 / `+` 并联），**别手解 FlgNet** |
| 标签点表 | `GetPlcTags` | 不用导 XML |

**工作流改写（重要）**：以前"读工程 / 编译 / 看值"都要 `python plc.py tia ...` 走一遍脚本；
现在**读和诊断直接用 MCP 工具**，只有"生成 LAD/spec 校验/门禁/仿真"才用 `plc.py`。
一次 `ScaffoldProject`（一个 JSON spec）比二三十个小调用快得多，且默认 `dryRun=true` 安全。

## 13. 符号名读写：`plc.py sym`（2026-11-14 新增）

**为什么加**：S7-1500 新建 DB 默认「优化块访问」，没有稳定偏移，MCP 的
`ReadPlcLiveValuesS7` 读不了；OPC UA 又要求 CPU 开服务。S7CommPlus 走**符号名**，
优化/非优化都能读，还能订阅、读报警、看真实标签名。

```bat
python plc.py sym --ip 192.168.0.20 --browse                         :: 列真实符号名
python plc.py sym --ip 192.168.0.20 --state                          :: RUN/STOP
python plc.py sym --ip 192.168.0.20 --read "DB_Motor.speed,DB_Motor.run"
python plc.py sym --ip 192.168.0.20 --write "DB_Motor.speed=12.5"
python plc.py sym --ip 192.168.0.20 --write-json "{\"DB_Motor.run\": true}"
```

- 实现在 `plc_assistant/online/s7sym.py`（薄封装，只做连接/读/写/浏览/状态，不做业务判断）。
- 依赖：`python -m pip install s7commplus`（已装 0.5.0，MIT）。
- 密码：`S7COMMPLUS_PASSWORD` 环境变量，或 `--password`（会留在 shell 历史，慎用）。
- **`--browse` 先看名字**：符号名大小写、引号都敏感，别猜。
- 失败会翻成人话（超时→查 IP/模式；拒绝→查 102；认证→查密码；找不到→`--browse`）。
- 地址段仍守第 6.8 节：仿真 `.20` 起，`.1–.9` 留给实体 PLC。

## 14. 版本管理：Git + VCI（2026-11-14 落地）

**现状（2026-11-30 更正）**：旧的 `D:\DeepSeek\PLC-Assistant` 目录已不存在（代码并入 `<TIA_SKILL>\v5\plc-assistant\`，
且**那里没有 `.git`**）。所以"看 diff / 能回滚"现在靠三层，不是靠 git 仓库：

| 层 | 工具 | 管什么 |
|---|---|---|
| 冻结基线 | `<TIA_SKILL>\v5\check.py`（`--update` 重新冻结） | 现场与包内是否漂移，逐文件报 |
| 动手前快照 | `work\_backup\<日期>-<主题>\`（`cp -a` 整目录） | 我要覆盖/删除前的原样，可整份盖回 |
| 工程级归档 | `vci_export.py --zap`（归档）/ `--sd`（导出 `.s7dcl` 供 diff） | 工程本身的版本留痕 |

要重新用 git 就在目标目录 `git init`，`.gitignore` 至少排除 `work\`（快照/测试工程/日志/安装包）；
`git checkout -- <file>` 会被 DSH 的安全网拦掉，回滚单个文件用 `git stash push -m "说明" -- <file>`。

**当初为什么上 git**（历史）：之前靠 `工作\_versions\` 存了 **39 个**手工快照目录，占 135 MB，
对比只能"打开两个文件夹肉眼比"。按行 diff 依然是目标，只是仓库随目录搬迁没了。
**约定**：
- `.gitignore` 排除 `work\`（快照/测试工程/日志/安装包），例外保留 `!工作/交接.md`。
- 每次改完 + 门禁全绿再提交，提交信息写"做了什么 + 为什么"，不写"update"。
- `plc.py snapshot` 保留（文件级保险）。

**接到 TIA 工程上（VCI，MCP 隐藏工具）**：
`CreateVersionControlWorkspace` → `ConnectProjectToWorkspace`（自动映射整个工程，不用点 TIA）
→ `SyncVersionControlWorkspace(ProjectToWorkspace, dryRun=false)` → 提交到你的仓库
→ 之后 `GetVersionControlStatus(changedOnly=true)` 逐块看哪块变了。
`WorkspaceToProject`（把文本导回工程）**需要 Pro 授权**，导出方向免费。
注意：VCI 只覆盖软件侧（FC/FB/OB/DB/标签表/UDT），**硬件组态和加密块不在内**。

**TIA 里的图形化 diff 要另装**：`Czarnak/tia-git-addin`（16★，MIT，Release v1.4.2）
是个 `.addin`，丢进 `D:\Program Files\Siemens\Automation\Portal V21\AddIns` 后
在 TIA 任务卡里启用，自带并排 LAD 高亮 diff。**没装**：Release 停在 2026-05-08，
且要重启 TIA 才能验证；要上再上，别在交付前动 TIA 安装目录。

### 14.1 VCI → Git 实测（2026-11-14 跑通，不是推演）

用 `交付\Lamp8Rotate` 的副本（`工作\_vci_test\`）在**独立无界面实例**里跑的，没碰用户工程：

| 步骤 | 实测结果 |
|---|---|
| `ConnectIsolated` | 成功，`isolated=true`，没碰任何已开窗口 |
| `OpenProject`（副本 .ap21） | 成功；PLC_1 是 **S7-1200 G2** |
| `CreateVersionControlWorkspace` | **folderPath 必须先存在**，否则直接报错（先 `mkdir`） |
| `ConnectProjectToWorkspace(dryRun=true)` | 遍历 36 个节点 → 映射 5 个对象：IO 变量表、默认变量表、Main、DB、FB；0 不支持 |
| `ConnectProjectToWorkspace(dryRun=false)` | 5 个全部 mapped，**映射时就把文件写出来了**，不需要再 Sync |
| `SyncVersionControlWorkspace` | 返回"nothing to synchronize" —— 因为 Mapping 已导出 |
| `GetVersionControlStatus(changedOnly=true)` | 改工作区文件后精确报 `PLC_1_IO \| Unequal`；改回后报 in sync |

**三个要记住的**：

1. **VCI 默认导出的是 SimaticML XML，不是 S7DCL**。一个 FB 就 **291 KB**（DB 9.4 KB、
   Main 5.2 KB、变量表 3 KB）。能 diff，但噪声大。**真要审逻辑，用
   `ExportAsDocuments` 导出 `.s7dcl`（S7DCL 才是给人看的）**，VCI 负责"有没有变"。
2. **`git checkout -- <file>` 会被 DSH 的 cc-safety-net 拦掉**（会永久丢未提交改动）。
   用 `git stash push -m "说明" -- <file>`，改动留在 stash 里还能取回。
3. **独立实例会自己退出**：`CloseProject` + `Disconnect` 之后约 1 分钟 `Siemens.Automation.Portal`
   就没了（只剩 `ObjectFrame.FileStorage.Server`，这个是常驻的，别当残留去杀）。
