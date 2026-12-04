# 官方一手资料索引（西门子官网 + 官方 GitHub，2026-11-22 核实）

> 用途：当 references/ 里的经验说法与官方口径不一致、或需要给出权威出处时，查这一篇。
> 只记录本次实际访问核实过的一手链接；二手博客不作为依据。核实日期 2026-11-22。

## 1. TIA Portal Openness 官方总入口（Entry 109792902）

<https://www.industry-mobile-support.siemens-info.com/en/article/detail/109792902>
（条目 ID 109792902，页面标注 Date 1/12/2026）

官方定位原文要点：
- Openness 是 TIA Portal **数字化工程的统一编程接口（API）**，基于 **.NET Framework 4.8**。
- 它是 TIA Portal 的**免费选项包，随标准安装自带，不需要单独许可证**（no separate license）。
  → 与本地 README "no license-enforcement code" 口径一致；注意区分"Openness API 免费"与"TIA 工程本身要 STEP7/WinCC 授权"。
- 覆盖面：数据交换、项目规划、工程组态、项目校验、在线服务；可用作 TIA Add-In、自定义工具到企业软件方案。

## 2. 官方系统手册入口（按版本对号入座）

官方总入口给出的手册链接，V20 起改为在线文档站 docs.tia.siemens.cloud，V19 及更早是 support 条目：

| 版本 | 系统手册（在线） | 条目 ID |
|---|---|---|
| V21 | <https://docs.tia.siemens.cloud/r/en-us/v21/tia-portal-openness-api-for-automation-of-engineering-workflows> | — |
| V20 | <https://docs.tia.siemens.cloud/r/en-us/v20/tia-portal-openness-api-for-automation-of-engineering-workflows> | — |
| V19 | <https://support.industry.siemens.com/cs/ww/en/view/109826886> | 109826886 |
| V18 | <https://support.industry.siemens.com/cs/ww/en/view/109815199> | 109815199 |

V19 中文 PDF（本地已有引用）：
<https://support.industry.siemens.com/cs/attachments/109826886/TIAPortalOpennesszhCN_zh-CHS.pdf>
V17 中文 PDF：<https://support.industry.siemens.com/cs/attachments/109798533/TIAPortalOpennesszhCN_zh-CHS.pdf>

手册目录里与本地经验直接相关的章节（V19 中文版编号）：
- 4.1.3 向"Siemens TIA Openness"用户组添加用户 → 对应 SKILL 铁律"必须加组并重新登录"。
- 5.2.8 连接到 TIA Portal / 5.2.14 独占访问 / 5.2.20 事务处理 → 对应 openness-hardening.md §22.4 批量写。
- 5.3.13 编译项目 / 5.3.15 保存项目 → 对应"编译 0 错再导出核对"。
- 5.2.2 已安装 Openness 版本信息 / 5.2.24 性能说明。

## 3. SIMATIC SD（S7DCL）官方定义 —— 修正本地口径

官方总入口 "Data formats and data exchange" 原文（重要，与本地"文本格式"说法对照）：

> Simatic Source Document is a **YAML-based exchange format** that is available with TIA Portal **V20** via the Openness API. This format follows an easy-to-read, text-based approach and is **compatible across TIA Portal versions from V20 onwards**. Export and import is continuously becoming available for more elements.

要点：
- 官方称 **SIMATIC SD**，是**基于 YAML** 的交换格式；本地口语叫"S7DCL 文本（.s7dcl + .s7res）"是同一事物，对外说明时用官方名 SIMATIC SD。
- **V20 起提供**，且官方明确"从 V20 起跨版本兼容"——这比本地"改版本头才能导入"的经验更宏观：S7DCL 路线本身是跨版本设计，版本头问题主要出在 SimaticML XML / HMI XML 导入。
- 官方专文：SIMATIC Source Documents - The Bridge to Modern Version Control，条目 **109994073**。
- 官方 LAD 表示专文（V20）：
  <https://docs.tia.siemens.cloud/r/en-us/v20/creating-and-managing-blocks/exporting-and-importing-blocks-in-simatic-sd-format-s7-1200-s7-1500/exporting-and-importing-blocks-in-simatic-sd-format-s7-1200-s7-1500>

三种数据格式分工（官方口径，别混）：
- **SIMATIC SD**：软件（块等）的文本交换格式，V20+ 首选，给人看、给 git diff 用。
- **SimaticML**：基于 XML 的软件数据交换（块、HMI 画面），TIA 内部导出/导入的底层格式；XSD 在 `<TIA 安装目录>\PublicAPI\Vxx\Schemas\`。
- **AutomationML (AML)**：基于 XML 的**硬件 CAx** 数据交换，供 EPLAN / TIA Selection Tool 用；对应 VCI 硬件版本控制路线。

## 4. 版本控制与长期稳定性（官方口径）

- 官方 VCI 文档：<https://docs.tia.siemens.cloud/r/en-us/v20/using-tia-portal-version-control-interface>
  → 印证本地 tooling.md §14：VCI 只覆盖软件侧，硬件组态不走 VCI。
- 官方"长期稳定代码"提示（见 §2 手册 5.2 节附近）：DLL 路径用版本无关写法（`Portal V*`，不写死 `Portal V19`）、文件扩展名用 `*.ap*` 而非 `*.ap19`、用 `OpenWithUpgrade()` 前向兼容打开。
  → 本地 SKILL "路径占位符化、按实际版本改目录"做法与官方一致。
- V21 兼容性：V21 的 SimaticML 导出永远是"当前版本格式"，导入保证 V18–V21；升级大版本后必须重跑 `verify_roundtrip.py` / `rebuild.py`（本地 openness-hardening.md §22.7 第 6 条已记，官方手册佐证其合理性）。

## 5. 官方 GitHub 仓库（一手，非营销站）

- **西门子官方 AI 扩展**：<https://github.com/siemens/tia-portal-ai-extensions>（MIT）
  - 官方 README 原文定位：可安装的 AI 插件，内含 Agent Skills；"**不是可执行库**：安装插件不会连接 TIA Portal、不会改工程、也不替代官方 Siemens 文档"。
  - 当前唯一插件 `tia-portal-openness-development-kit`，**32 个技能**，Openness 内容**基于 TIA Portal V21**。
  - 已验证客户端是 **GitHub Copilot CLI**；其它客户端"可能兼容但未验证"→ 本地 SKILL 引用其经验时按"参考、非官方承诺"对待。
  - 这就是 `openness-hardening.md` 的来源仓库，抓取日期 2026-11-17。
- **西门子官方自动化 GitHub 组织**：<https://github.com/tia-portal-applications>（官方总入口 Community 段列出）。
- 官方技术论坛：
  <https://support.industry.siemens.com/forum/ww/en/search/conf/243/?page=0&pageSize=10&text=openness>

## 6. 与本地经验的差异处置（避免自相矛盾）

1. 本地把 `.s7dcl` 称"文本格式"没错，但对外/投稿说明统一写官方名 **SIMATIC SD（基于 YAML）**，更权威。
2. "跨版本兼容"：官方对 SIMATIC SD 明确 V20+ 跨版本；本地"改 Engineering version 头"的经验针对 **SimaticML XML / HMI 导入**，两者不冲突，别混为一谈。
3. "Openness 免费"指 API 选项免费；工程授权（STEP7 / WinCC / 运行时授权如 OPC UA server runtime）另算——本地 sim-bench / tooling 里提到的授权要求仍成立。

## 7. V21 Openness 新能力与 Add-In 兼容（2026-11-23 核实）

来源：V21 技术 slides（条目 109989772）、V21 发布说明、SIOS 总入口 109792902。

### 7.1 V21 新增 Openness 能力（对本地铁律的增强）

- **DB 实际值快照（actual-value snapshot）**、**快速 PLC 比较（在线/离线）**：直接增强本地铁律"导入后必须导出核对"——从纯文本 diff 升级为"文本 diff + 在线实际值/比较"双重核对。
- 更丰富的块属性读写、**多语言注释**、group/object 重命名、**写保护管理**、按设备访问 PLC tag、NVT 库工作流。
- **VCI 扩展**：支持项目库对象、SIMATIC SD 块交换、对象过滤、列过滤、workspace 导出设置。
- 硬件/在线：SCALANCE 与 S7-1200 G2 的连接管理与硬件参数访问、Safety Validation Assistant（安全验证助手）。

> 注意：以上是**版本级能力清单**，具体 API 方法名以 V21 系统手册"What's new"章节为准，本地未逐个实测。配套 CI 用法见 `references/ci-git-workflow.md`。

### 7.2 Add-In 模型 V21 重构（重要兼容警示）

- **V20 及更早的 Add-In 与 V21 不兼容**，必须适配新的模块化 Add-In 模型（区分 System Add-Ins / User Add-Ins；用户 Add-In 可免管理员安装）。
- 做 Add-In 时用官方 `tia-addin-build-package`（组织 <https://github.com/tia-portal-applications>）省掉脚手架搭建。
- 本包主业是 MCP/脚本操作 TIA，**暂未做 Add-In**；若以后做，先读这条再动手。

## 8. change-detection：官方四个 Provider（"导入后核对"的精确用法）

来源：官方 Openness Development Kit 的 `change-detection` 技能（2026-11 核实）。

官方口径很明确：**Openness 没有"一键 diff 工程"的 API**，变更判定要按对象粒度分而治之，四个 Provider 各管一段：

| Provider | 回答的问题 | 适用 |
|---|---|---|
| `ProjectBase.CreationTime` / `LastModified` | 工程整体动过没有 | 最廉价的前置粗筛，毫秒级决定要不要往下查 |
| `PlcChecksumProvider` | 程序（可编译部分）编译后的校验和变没变 | 判断"我这次导入到底改没改程序" |
| `FingerprintProvider` | 单个块 / 数据类型的指纹，按 **Code / Interface / Attributes / Comments** 四个面分别给 | 定位到"哪个块的哪个面变了"，而不是整块判"变了" |
| `SafetySignatureProvider` | Failsafe 块的细粒度签名 | 只对安全程序用，普通块不适用 |
| `ObjectIdentifierProvider` | 对象的稳定唯一 ID | 跨工程、跨版本追踪"同一个对象" |

用法顺序（对本地"导入必导出核对"铁律的精确化）：

1. 先比 `LastModified`——没动过就结束，省掉全量遍历；
2. 再比 `PlcChecksumProvider`——程序没变就不必逐块比；
3. 变了再用 `FingerprintProvider` 按四个面定位，输出"`FB_xxx`: Code, Comments"这种粒度；
4. 安全块单独走 `SafetySignatureProvider`。

为什么比自算哈希好：文本 diff 会被空白、注释、导出顺序干扰；文件哈希只能答"整块变了"。把注释加一行，指纹只会报 `Comments` 面，其余三个面不动——这就是"改了什么"和"改没改"的区别。

> 状态：本包 `scripts/verify_roundtrip.py` 目前用"源文件哈希 + 块内容哈希"做核对，尚未接入上述 Provider（需真实 TIA 在线编译）。
> 总包 `bridge/tools/git/changeset.py` 已按这套 API 实现，可作为接入时的参考实现。**具体方法签名以 V21 系统手册为准，本地未逐个实测。**
