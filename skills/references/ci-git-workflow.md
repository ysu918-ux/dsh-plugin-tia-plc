# VCI + Git 的 CI 工作流（把 LAD 蓝图 / golden 回归嵌进流水线）

> 2026-11-23 整理。依据：SIOS 总入口 109792902、V21 技术 slides（条目 109989772）、
> 官方 `siemens/tia-portal-ai-extensions`、以及 Git+VCI 实践（althera.it / plccode.ai，二手，仅作流程参考）。
> 目的：把本包已有的「LAD 蓝图库 + golden 架构回归」从"文档/本地脚本"升级为"可进 CI 的校验环节"。

## 官方依据（为什么现在值得做）

- **SIMATIC SD 成为通用文本交换格式**：V20 起 SD 是基于 YAML 的文本格式；V21 进一步扩展到
  LAD / FBD / SCL / DB / PLC 类型及混合块。官方定位就是 **Git-based CI 的使能器**——块终于有了
  可读、可 diff 的文本形态。
- **VCI（Version Control Interface）**：把工程对象映射成 workspace 里的文件，并显示"工程与文件是否一致"。
- **官方口径的边界**：TIA **没有内置 CI/CD**。可行路径是 **Git 版本化导出文件 + 外部比较工具 +
  Openness API 驱动编译/下载**。别指望"TIA 像 IDE 一样自动 merge"。

## 三层流水线（核心）

```
导出(文本)  →  golden 架构断言  →  编译检查  →  受控导入/下载
   │                │                  │              │
 VCI/SD          本包 run_golden     Openness      人工确认后
```

| 阶段 | 做什么 | 用本包哪个资产 | 失败即拦 |
|---|---|---|---|
| 1 导出 | VCI workspace 导出 SD/SCL/XML 文本 | `scripts/vci_export.py`、`verify_roundtrip.py` | 导出不一致 |
| 2 架构断言 | 锁定架构约束不被改坏 | `tests/run_golden.py`（退出码 0/1/2） | 断言 FAIL |
| 2b 静态检查 | SCL 非 ASCII / 保留字 / 除零等 | `scripts/scl_lint.py`（error 退出 1） | 有 error |
| 3 编译 | Openness `CompileSoftware` 0 错 0 警 | 见 `references/openness-hardening.md` | 编译有错 |
| 4 导入 | 受控导入回工程并复核 | 四步法 `update_blocks.py` + 导出核对 | 导出与预期不符 |

## 落地步骤

1. **定基线**：确认现场在跑的工程版本，导出格式优先 SIMATIC SD（V20+），否则 SimaticML XML。
2. **建 VCI workspace**：指向 Git 仓库内目录（如 `plc/src`），把块/变量表/数据类型拖入，TIA 每对象写一文件。
3. **提交规范**：原子提交，消息带工单号+原因（例：`WO2231: FB_Conveyor 卡料延时 2s→3.5s`）。
4. **挂 golden**：在 CI 里加一步 `python tests/run_golden.py`，非 0 即失败。
   新增机构时先往 `tests/fixtures/` 放编译通过的真实源码，再在 `tests/` 下写 `*.json` 用例锁约束（见 `tests/README.md`）。
5. **归档**：发布版本时整工程归档 `.zap`（用 Git LFS 或 Release 附件），并打 tag。文本 diff 看变更，归档管恢复。
6. **回导验证**：从仓库导入副本工程 → 编译 → 与原工程做 offline/offline 比较，确认无偏差。

## 分工与边界（别踩）

- **文本可 diff**：SD / SCL / XML / UDT。**二进制难 merge**：`.zap`、硬件组态（走 AML/CAx，不进 VCI）。
- **冲突不会消失**，只是更好管——TIA 提供比较与同步基础，merge 仍靠团队流程。
- **合规措辞**：Git 是变更控制/评审/追溯的使能器，不等于满足 IEC 62443 / NIS2；合规还靠治理与流程。
- **版本兼容**：高版本导出的文件不能导入低版本；仓库 README 记录所用 TIA 版本。

## 实测声明

本文件是工作流方案，未在真实 CI 环境端到端跑通。第 2/3/4 层涉及本机 TIA / PLCSIM，
按铁律由用户自行启动后再接入；golden 文本断言层（第 2 层）开箱即用、可直接进任意 CI。
