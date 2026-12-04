# PLCSIM 失败史（§16.3–§16.7，2026-11-14~15）

> 本文件是 `plcsim-download.md` 的附录：**只在真撞墙时才读**。
> 保留这些过程有两个用处：① 别人问"为什么不试试 X"时，这里有答案；② 环境升级后值得重新验证。
> 现在的成功路径在 `plcsim-download.md`（复制能出卡的工程 + `SimDownload.exe` + `sim_card_boot.py`）。

### 16.3 还差最后一步（**历史记录**：2026-11-15 已按 §19.4 的节奏跑通，16.3–16.7 是当时的失败过程，别照着重试）

卡生成成功，但 **1214C G2 实例上电后立刻 `ShuttingDown`**（会写 `RData\retain_*`，说明卡被读了），
`Run()` 报 `-52 IsEmpty`。已排除/已试：
- 预置 `sim_hwdb.ini` 成真实 MLFB `6ES7 214-1AH50-0XB0` → 仍然 ShuttingDown
- 换全新实例、先写卡再上电、先改 hwdb 再上电 —— 都试过

对比参照：`Persistence\BallSortSim`（以前用 TIA GUI 下载出来的）里 `sim_hwdb.ini` 是真实 MLFB，
且 `SIMATIC_MC` 只剩 6 个文件（卡被"吃掉"了），说明 **TIA 正常下载写出的卡/附带状态**与
"纯文件生成的卡"不完全等价。下一步方向：① 用 S7-1500 工程验证（V8 的虚拟内核是 S7-15xx 固件 V4.0，
G2 可能只是有限支持）；② 对比 TIA 下载后 `SIMATIC_MC` 与 `sim_hwdb.ini` 的差异，补齐缺失状态。
SimDownload 探针的 `--probe` / `--dry` 两个开关可复用（该探针为本机自建工具，构建方法见 `plcsim-download.md` §16.1/§16.2，不随本技能包分发）。

### 16.4 S7-1500 路线的实测结果（2026-11-14，仍未打通）

想用"V8 虚拟内核是 S7-15xx"这点验证方法本身，于是用 MCP `ScaffoldProject` 建了个
`S1500Sim`（1511-1 PN，`6ES7511-1AK02-0AB0`，软件编译 0 错）。结果：

1. **卡生成被硬件编译挡住**：`Download` 报 `硬件配置编译完成，但出现错误`。
   `CompileHardware` 给出 3 个错（1 个警告）：
   - 访问控制用了"按访问级别"，但没设全访问密码
   - 机密配置数据密码未配置
   - 没有该密码就无法配置 PLC 通信证书
2. **G2 的修法在 1500 上不适用**：`plc.py security --mode all` 报
   `Additional protection of downloadable configuration data is not supported.`
   （`PlcMasterSecretConfigurator.ProtectAllPlcConfigurationWithPassword` 在 1511 上不支持）
3. `DumpDeviceAttributes(PLC_1, "Access")` 里**没有** `PlcAccessControlConfiguration`；
   MCP 的 `devicePath` 也不接受 `PLC_1/PLC_1` 这种子项路径（报 Device not found）。

**结论**：1500 要先解决"访问控制/密码"这组硬件配置，否则卡根本生成不出来；
`PlcSecret.cs` 那套是给 G2 写的，不能平移。下一步要么在 1500 上改用
`SetCpuCommonSettings` 逐属性改（先用 `DumpDeviceAttributes` 不带过滤列出真实属性名），
要么直接用 GUI 建一个能跑的 1511 实例、把它的 `sim_hwdb.ini` 与卡逐文件对比。

### 16.5 上电 ShuttingDown 的真因（2026-11-14，源码级证据）

读 `Sparkz400/TIA_MCP` 的 `src/TiaMcp.Simulator.V8/SimulationPowerOnFailure.cs`：
PLCSIM 上电失败被分成两类，其中

    WarningPasswordForProtectionError
    → "The selected simulated CPU requires its confidential configuration protection password.
       This is separate from project/CPU user authentication and licensing."

**这正是我们卡住的原因**：卡是带保护的，PLCSIM 上电时要"机密配置保护密码"，
而 `IInstance` 上**没有任何 password/protect 成员**（只有 manager 的 `SecurityMode`），
PLCSIM 侧没有给密码的入口。

**他们的解法**（`simulation_provision_scratch_credential`）：
1. 先建**空**实例并上电（无卡）→ PLCSIM 返回 OK、状态 STOP
2. 用 Openness 连上这个仿真实例 → `OnlineProvider.GoOnline()` → **`SetPlcMasterSecret(SecureString)`**
   把密码灌进仿真的 CPU
3. 断电 → 把带保护的卡放进 `<Persistence>\<实例>\SIMATIC_MC` → 再上电

本机 API 已验证存在：`Siemens.Engineering.Online.OnlineProvider.SetPlcMasterSecret(SecureString)`
与 `ResetPlcMasterSecret()`（`Siemens.Engineering.Base.dll`）。

**顺带纠正一个假设**：这不是 G2 特有的。为做对照新建的**经典 1214C（6ES7214-1AG40-0XB0）**
工程，硬件编译同样报两条：
`Password for confidential PLC configuration data is not configured` /
`The PLC communication certificate cannot be configured without the password…`
→ **V21 下 1200 全系**硬件编译都强制要这个密码，所以生成的卡必然带保护，PLCSIM 上电必然要密码。

**唯一还没验证的点**：Softbus 下 Openness 能否 `GoOnline` 到实例（下载那条路不行，
在线未必不行）。不行就切 TCP/IP + 虚拟网卡——他们 `plc_online_compare` 在 TCP/IP 下有成功记录。

### 16.6 灌密码这条路撞到的墙：TLS 证书（2026-11-14，最后一公里）

按 16.5 的方案写了个本机一次性 C# 探针（下称 SimProvision；`GoOnline()` → `SetPlcMasterSecret`，源码不随包分发），
配合 `工作\_sim_full.py` 编排：建实例 → **空实例上电成功**（`PowerOn=OK / Stop`）→ 灌密码。
结果两连败，都卡在"连上去"这一步：

| 尝试 | 结果 |
|---|---|
| 直接 `GoOnline()` | `Changing to online mode failed: 'Connection to device cannot be established. The device is not trusted. Please check the certificate.'` |
| 先 `online.Configuration.EnableLegacyCommunication = true` 再连 | `NonRecoverableException`（TIA 直接进坏状态），第二次连报 `The connection cannot be established.` |

查到的相关属性（`--dump` 实测）：
- `OnlineProvider.Configuration` 只有两个属性：`EnableLegacyCommunication`(RW)、`IsConfigured`(R)；`Modes` 里只有一个 `ConfigurationMode`
- CPU DeviceItem 上有 `PlcCommunicationCertificate = (null) [ReadWrite]`、`SysLogTrustedCertificateIds`
- 而硬件编译的第 2 个错误正是 **"The PLC communication certificate cannot be configured
  without the password for confidential PLC configuration data"**

**于是成了个死结**：证书要密码 → 密码要在线灌 → 在线要证书。TIA GUI 能破，是因为它
在下载/启动仿真时自己处理了证书信任；Openness 侧没找到等价的"信任该证书"开关。

**下一步两个方向**（都没验证）：
1. 试 `PlcCommunicationCertificate` 的可写值（可能是枚举，能设成"不启用安全通信"），
   设完重跑硬件编译看第 2 个错误是否消失；消失则卡不带保护、PLCSIM 直接能上电。
2. 借一次 TIA GUI 的"启动仿真"（它会把密码和证书一起处理好），把得到的实例存储目录
   `Persistence\<实例>\` 整份复制给后续实例复用——半自动，但今天就能跑。

### 16.7 破 TLS 死结的四次尝试（全部失败，别再重复）

| 尝试 | 结果 |
|---|---|
| `CommunicationMode = 0`（CPU 属性，原本 1） | 硬件编译**同样 2 个错**，无变化 |
| `PlcCommunicationCertificate` | 类型是 `Certificate` 对象（不是字符串/枚举），当前 `null`，没法随手设 |
| `UnprotectAllPlcConfiguration()` / `Unprotect()` | 报 `Additional protection of downloadable configuration data is not supported`（经典 1200 也一样） |
| 克隆已跑过的实例存储（`BallSortSim` → `BallClone`） | PowerOn=OK / Stop，但 `Run()` 报 `-52 IsEmpty` —— 克隆出来是空 CPU |

另外确认：`EnableLegacyCommunication` 在 `GoOnline` 前设会让 TIA 抛 `NonRecoverableException`；
Openness 的 `Siemens.Engineering.*` 里**没有**证书管理器/信任 API（只有 .NET 自己的 X509 类型）。

**所以 V21 下"受保护的卡 + PLCSIM"只能由 TIA 自己破环**：GUI 点一次「在线 → 启动仿真」，
TIA 会在下载时同时处理密码和证书。之后实例就绪（`Persistence\<实例>` 有内容），
后续只读/读写可以全自动，但**每次要新实例时那一下点击省不掉**，除非做 GUI 自动化。
