# 设备模型 + 用例回归测试台（§19 拆出，2026-11-17）

> 本文件是 `SKILL.md` 的深入阅读部分，只在需要时读。主文件里的编号保持不变。

## 19. 设备模型 + 用例回归（PLCSIM 上的"真实工况"测试台，2026-11-16 跑通）

用户不想买 SIMIT / NX MCD（首年 15~20 万），要求**在 PLC 程序里把设备"造"出来**，然后在 PLCSIM 上按真实工况跑用例。
已落地一套可复用的：5 个设备模型 FB + 3 个聚合块 + 1 个 python 测试台，**14/14 通过**（2026-11-16 22:20）。
源码：`D:\DeepSeek\TIA-Skill\bridge\work\motion_sim\src\`（一个块一个 `.scl` 外部源，UTF-8 **with BOM**）
测试台：`D:\DeepSeek\TIA-Skill\bridge\work\motion_sim\tools\run_tests.py`（`python run_tests.py msim`）
工程：`D:\DeepSeek\TIA-Skill\bridge\work\motion_sim\tia\SimBench\SimBench.ap21`（从已验证能出卡的工程复制而来，见 §16）

### 19.0 为什么不用官方"仿真轴"
- S7-1500/1500T 的 TO 有 **Simulation mode**（帮助 `TFTOSMCAxiszhCN/122095899659/86303261579.htm`）：轴按设定值延时生成实际值，无需驱动与编码器；但**硬限位/零位凸轮不生效**、`MC_Power` 立刻使能、`MC_Home` 立即完成不产生运动、`MC_TorqueLimiting` 不出扭矩。S7-1200 系列没有这个模式。
- 西门子论坛 2014 年就有人问"控制器和驱动器都仿真"，被指去读 V13 手册 9.5 章，**13 年没人给出"驱动也仿真"的答案**（[帖子](https://sieportal.siemens.com/en-sg/support/forum/posts/s7-1500-motion-control-simulation/115355?viewmode=print)，注意 HTTP 直抓 403，要用真浏览器）。
- 所以这条路（把驱动器/负载/编码器写成 PLC 内的 FB）是补那块空白：能测故障、能回归，代价是无电流环/谐振等物理细节（见 19.5 能测/测不到）。

### 19.1 块清单（抄这套结构）
| 块 | 作用 | 要点 |
|---|---|---|
| `FB_PlantSim` | 机械负载 | 一阶滞后 `rVel += (cmd-rVel)*dt/rTau`、摩擦死区 `rFric`、`rPos += rVel*dt`；`rTau/rFric` 做成 INPUT，伺服用 0.02 |
| `FB_ServoSim` | 伺服轴 | **参考轨迹（限速+限加速度）+ 速度前馈 + 位置环 P**；使能延时 0.1 s、到位窗口、跟随误差（持续 0.3 s 超限才报警）、软限位只在"继续往外走"时报 2 |
| `FB_EncoderSim` | 增量编码器 | `diRaw := REAL_TO_DINT(rPos*rCountsPerMM)`；A/B 用 `diRaw MOD 4` 位相、Z 每 1000 计数、`bWire=FALSE` → 断线冻结 |
| `FB_VFDSim` | 变频器 | 加减速斜坡（`rFreqMax/rAccT`）、频率→转速含 3% 滑差、自由停车、过流 1 / 超频 2 / 过热 3 |
| `FB_StepperSim` | 步进 | 频率与加速度上限、位置累加；**落后超过 `rStallWin` 且持续 0.5 s** 才判丢步（不要一见落后就报） |
| `FB_PlantCluster` / `FB_DriveCluster` | 聚合块 | 把上面几个串起来、`RUNTIME(MEM:=)` 实测 dt 后分发给各模型，输出打平供 API 读写 |
| `FB_AxisGroupSim` | 两轴直线插补 | `rDx/rDy→rDist`、单位向量 `rUx/rUy`、`rVelT := 20*rDist` 限幅 `rVelMax`、加速度限幅；参考点按 `rVel*rU*dt` 前进，驱动两套 Servo+Plant；输出 `rActX/rActY/rRefX/rRefY/rPathErr` |
| `DB_Cluster` / `DB_Drive` / `DB_Axis` | 实例 DB | `DATA_BLOCK "DB_Cluster" { S7_Optimized_Access := 'TRUE' } "FB_PlantCluster" BEGIN END_DATA_BLOCK`，**不能写 `VERSION`** |
| `OB_Main` | OB1 | `"DB_Cluster"(); "DB_Drive"(); "DB_Axis"();` |

### 19.2 四个会让模型"看着对、实际错"的坑（都踩过）
1. **`rDt` 别写死**。写死 0.01 s 而实际扫描 1 ms，模型时间比真实慢 10 倍（100 mm 指令走 41 mm 就停），还会把跟随误差拖到持续超限。
   用 `#rSec := RUNTIME(MEM := #tMem);`（`tMem : LReal`）取实测周期，钳到 `0.0002 ~ 0.05` s，异常回 0.001。
2. **`RUNTIME` 的签名**：`RET_VAL` 是 **LREAL 秒**、`MEM` 是 **InOut LREAL**。
   写成 `TIME_TO_DINT(RUNTIME())` 或 `MEM := Time变量` 会报 `Parameter 'MEM' has to be used.` / `Invalid data type.`。
3. **跟随误差不要跟"位置指令阶跃"比**。大阶跃自然有几百 mm 误差，一超限就报警 → 电机永不动。
   正解是驱动器那套：内部生成限速限加速度的**参考轨迹**，`fErr = 参考位置 - 实际位置`，前馈 `velCmd = trajVel + Kp*fErr`；报警要"持续 N 秒超限"。
4. **摩擦死区会吃掉最后几十微米**，永远进不了到位窗口。死区给 0.02 mm/s 量级（真实伺服分辨率 0.001 mm）。

### 19.3 用例（可当回归基线）
TC1 使能就绪（0.1 s）/ TC2 定位 100 mm（1.2 s）/ TC3 跟随误差报警（0.5 s）/ TC3b 报警复位 / TC4 软限位超程 / TC5 编码器计数跟随 / TC6 断线冻结 / TC7 变频器 0→50 Hz 斜坡（1.0 s、1455 rpm）/ TC8 过载过流 / TC9 步进 10000 步到位（0.7 s）/ TC10 步进丢步 / **TC11 两轴直线插补 (100,100)（2.2 s、轨迹偏差 0.18 mm）** / **TC12 变频器多段速 10→50 Hz** / **TC13 步进回零**。
用例之间必须能独立重跑：`FB_PlantSim` 有 `bReset`（清零 `rPos/rVel`），否则上一轮停在 100 mm，下一轮从半路起步、"轨迹偏差"会是几毫米的假失败。
跑法：实例名当参数（`msim`），读写走 `DB_Cluster.<成员>` / `DB_Drive.<成员>` 符号名。

### 19.4 出卡/重启实例的固定节奏（这里出错最多）
`ImportPlcExternalSource`(CallTool) → `GenerateBlocksFromExternalSource` → `CompileAndDiagnosePlc`(0 error) → `SaveProject` → `CloseProject`
→ `SimDownload.exe --project ... --device PLC_1 --out ...`（卡 74 个文件）→ `sim_card_boot.py 卡目录 msim`（**后台常驻，进程退出实例就消失**）
→ pythonnet 连 `SimulationRuntimeManager().CreateInterface("msim")`。
改一次程序要重走整条链。**两条必踩的坑**：
- **`GenerateBlocksFromExternalSource` 不会覆盖已存在的同名块**（返回 success 但块纹丝不动）。必须 `DeletePlcExternalSource(名字)` → 再 import → 再 generate；**实例 DB 也要 `DeletePlcBlock` 后重新生成**，否则 DB 里还是老接口。判断方法：看 PLCSIM 标签表条数/新成员在不在。踩过一次后 OB1 没更新，`DB_Axis.rDt` 一直是 0、多轴一条都不动，而编译 0 error。
- **PLCSIM 复用实例不会重载新卡**：`PowerOff` 返回 None 也不保证断电。必须 `IInstance.UnregisterInstance()`（实例上的方法，`SimulationRuntimeManager` 没有）→ `RegisterInstance(ECPUType.CPU1200G2_Unspecified, 名字)` → 拷 `DefaultStoragePath\<名字>\SIMATIC_MC` → `PowerOn` → `Run` → 常驻。脚本：`work\motion_sim\tools\boot_fresh.py`。另：标签枚举是 `inst.TagInfos`（不是 `TagInfoList`），读不存在的标签抛 `Error Code: -4, DoesNotExist`。
坑：项目被 MCP 打开着时 `SimDownload` 报"已在计算机上被用户 Administrator 打开"；`ImportFromDocuments` 只认 `.s7dcl`，`.scl` 必须走 `ImportPlcExternalSource`。

### 19.5 这套东西能测什么、测不到什么（别吹）
- **能测**：时序（使能→就绪、到位时间、报警响应）、状态机与互锁、越界/断线/丢步/过载等**边界条件**、编码器计数与方向、变频器斜坡/多段速、步进加减速与回零。
- **测不到**：谐振/齿槽/刚性、电流环带宽、EMC、线缆延迟、真实惯量下的振荡。这些只能真机或 HIL。
- 对用户口径：说清楚是**程序级设备模型**，不是电气/机械仿真，不要暗示"等价于真机"。

### 19.6 变异测试：回归台自己也要被检验（2026-11-17）

用例全绿不等于用例有用。`work/motion_sim/tools/mutate.py` 故意改坏一处源码，看**预期用例**会不会红：

| 变异 | 通过 | 实际变红 |
|---|---|---|
| `FB_ServoSim.rAccMax` 500 → 5 | 10/14 | TC2 TC3 TC4 TC11 |
| `FB_EncoderSim.rCountsPerMM` 1000 → 900 | 9/14 | TC2 TC3 TC4 TC5 TC11 |
| `FB_StepperSim.rStallWin` 5000 → 1e9 | 8/14 | TC2 TC3 TC4 TC5 TC10 TC11 |

三处全被抓到，源码恢复后基线复跑 14/14。
判据只能是「**预期失败 ⊆ 实际失败**」：失败会连锁（TC2 不到位 → TC3/TC4/TC11 跟着红），不许要求"只红一条"。

### 19.7 时间加速：`IInstance.ScaleFactor`（支持，但要分档）

PLCSIM Advanced 的 `IInstance.ScaleFactor`（get/set）是真时间缩放，实测 `0→100 mm`：1× 1.561 s、10× 0.158 s、100× 0.021 s。
模型用 `RUNTIME(MEM := ...)` 取时，加速后模型时间自动跟着走，不用改程序。
**坑**：同一套 14 条用例在 10× 下只有 12/14，红的是纯时间判据的 `TC3`（误差需持续 0.3 s）和 `TC7`（判据含到达时间）。
所以：功能类用例开 10× 省时间，时间类必须 1×；**跑完把 `ScaleFactor` 设回 1.0**，否则下次基线莫名变红。
