# S7 语义决策与方言偏差清单（S7_DECISIONS / S7_DEVIATIONS）

参考开源 IEC 61131-3 工程治理规范（truST Platform），将本包在西门子 TIA Portal V20/V21 下的关键语义决策与刻意偏差集中固化，避免每次靠口头回忆。

## 一、S7_DECISIONS（标准未定或西门子专属的实现决策）

1. **整数除法与取模**：向零截断（`-7 / 2 = -3`），`MOD` 符号跟随被除数（`-7 MOD 2 = -1`），而非 Python 的向下取整。
2. **浮点精度与舍入**：`REAL` 严格按 IEEE 754 单精度 `float32` 舍入；`ROUND` 在 `.5` 处采用远离零规则（`ROUND(2.5)=3`，`ROUND(-2.5)=-3`）。
3. **模拟量指令钳位**：`NORM_X` 钳位在 `[0.0, 1.0]`，`SCALE_X` 钳位在 `[MIN, MAX]`，避免原值超量程时仿真与真机出现偏差。
4. **SIMATIC SD 编码契约**：`.s7dcl` 与 `.s7res` 强制 UTF-8 with BOM；`.s7res` 仅使用 `zh-CN` YAML。
   `.scl` 外部源：**纯 ASCII 才可以不带 BOM；只要出现中文（注释、块名、字符串）就必须 UTF-8 with BOM**——无 BOM 时 TIA 按 GBK/ANSI 读，中文变乱码、常报假语法错。实测语料 33 个 `.scl` 里 29 个带 BOM；原先无 BOM 的 4 个中，含中文的两个（`work/motion_sim/src/FB_VFDSim.scl` 及其技能副本）已于 2026-11-30 补 BOM，另两个纯 ASCII 的保持无 BOM（合法）。`scl_lint.py` 规则 14 现在把"含非 ASCII 但缺 BOM"报为 warn。
5. **OB 调用语法**：LAD 块调用结尾不得带分号（`"DB_x"(...)` 而非 `);`），导入后必须执行 `ExportAsDocuments` 回读核对。

## 二、S7_DEVIATIONS（相对通用 IEC 61131-3 的刻意偏差）

1. **禁用块内绝对地址**：`scl_lint.py` 将 `%I/%Q/%M/%DB` 直接标为 `error`（统一走符号表与接口传参）。
2. **IEC 定时器禁止放入条件分支**：`lad_to_scl.py` 与代码生成器强制把 `TON/TOF/TP/TONR` 置于条件外（`IN := <cond>`），避免 `IF` 为假时定时器不复位。
3. **西门子 Styleguide V2.1.0 设为可选档位**：考虑到历史工程大量使用中文符号名，`scl_lint.py` 通过 `--styleguide` 可选开启 `stat`/`temp`/`inst` 前缀与禁直访全局 DB 检查，默认不阻断既有中文工程。
4. **不猜测未知元件语义**：`OK`/`NOK`、`Calculate`、`FieldRead`/`FieldWrite`、`RD_SYS_T` 在本地仿真中明确标为「结论不可信」，绝不静默返回 `False`。
