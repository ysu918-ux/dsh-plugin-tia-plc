# 更新日志

本项目遵循语义化版本。格式参考 Keep a Changelog。

## [1.2.3] — 2026-11-30

全量精读（88 个文件 / 24,707 行，含 34 个脚本逐段读）后的修复。这一版的重点是
**把"看起来能跑"改成"跑出来的结果是真的"**：关掉假绿色、修掉会崩的路径、把误报压掉。

### 修复（LAD 四件套）
- `lad_fold.py` 取反不再输出 `¬`（U+00AC）：中文 Windows 的 GBK 控制台编不出来，
  `--net 3` 直接 `UnicodeEncodeError` 崩栈；改为 `NOT`。
- `lad_fold.py` 解析 `<Instance>`：以前只有 Call 分支赋值 `instance`，定时器的多重实例名
  全丢，反向生成写出 15 个同名 `#inst_TON_39`；现在按 `Scope` 分别输出 `#局部实例` / `"全局DB"`。
- `lad_fold.py` / `lad_to_scl.py` 引脚名统一小写：真实 XML 里是 `IN`/`PT`/`Q`/`ET`，
  候选表是小写 → 查不到 → 每个 TON 的 `IN` 都被写成常通 `TRUE`（v4 的核心卖点形同失效）。
- 比较框（`Ge/Le/Gt/Lt/Eq/Ne`）按**触点**折进布尔式（`(a >= b)`），不再是 `[Ge][29]` 占位符；
  已知功能框（Move/Add/TON…）按 ENO=EN 让能流穿过，不再用 `[Move][53]` 污染下游条件。
- `lad_to_scl.py` 不再产出不可编译的假代码：条件里只要还剩 `[P]`/`[Box][UId]`/`[反馈]`
  这类伪记号，就只写一行 `// 未生成 …` 注释并计入汇总；`--check` 也会把残留伪记号判为不合格。
- `lad_fold.py` `OUTP` 全小写判定、`"Accesses"` 死分支、`--net N` 把"过滤后 1 段"当整块段数，一并修掉。
- `lad_render.py` Pillow 改为**按需导入**：`lad_lint.py` 这类纯结构检查不再连带依赖 Pillow。

### 修复（导入前闸 s7dcl_lint）
- `SEM002` 真正按 **NETWORK** 判（用新加在 `Rung` 上的 `net` 字段）：以前是全文件字典，
  "一段置位、另一段复位"这种正常写法也会被报成"同段"。实测两段样本由 1 条误报 → 0 条。
- docstring 补全 **27 个检查码全表**（原来只写"三类"，漏了 IMP001–008、ELE001、ELE005、
  STR012、STY000、SEM003、SCL001 共 14 个码），并更正 `parse()` 返回值说明（2 元组不是 3 元组）。
- 删死代码 `RE_ANNOT` / `block_ids`；把不存在的"pitfalls 坑 55"改成"工具坑 49–54"；
  "33 篇实战记录"改成可核对的出处。

### 重构（LAD 规则只写一遍）
- 新增 `scripts/lad_rules.py`：电气/语义检查（ELE001–006、SEM001–003）的**唯一实现**。
  `s7dcl_lint.py`（.s7dcl 文本）与 `lad_lint.py`（FlgNet XML）各自把输入归一化成 `El`，
  规则只在这里写一遍。此前两边各写一套、7 项重叠且口径相反（"双线圈"一个按 NETWORK
  一个按整文件），同一段程序过两个工具会得到相反结论。
- 语义检查一律**按 NETWORK** 判（SEM001 也从"整文件"收窄到"同一段"）。
- `lad_lint.py` 的输出带上检查码（GRA001–007 是图结构独有的：电源轨可达、汇合块、使能、参数未赋值），
  两份报告现在能直接合并去重；两个工具都加 `--codes` 打码表。

### 修复（`verify_gate` 的 export_verify 从"永远 MISSING"变成有生产者）
- 新增 `verify_gate.py export-check <导出目录>`：查 `.s7dcl`/`.s7res` 的 BOM、`.scl` 含中文缺 BOM、
  双 BOM、每个 `.s7dcl` 过一遍导入前闸、配套 `.s7res` 是否缺失；通过就自动 `record export_verify`。
- 新增 `verify_gate.py stage-table`：四个阶段分别由谁产证，一眼看清。
  此前 `check-deliverable` 默认要求 `export_verify` 却没有任何工具去记录它，等于永远不许交付。

### 修复（工具链路径，平铺进技能包后必踩）
- `tia_paths.py` 新增 `bridge_root()`：`TIA_BRIDGE_DIR` → 向上找含 `tools/`+`work/` 的层 →
  `<层>/bridge/{tools,work}` → 旧布局兜底。`<TIA_PORTAL_DIR>` 的自动化根目录也改成退到
  `…\Program Files` 这一层（原来只退一层再拼 `Siemens/Automation`，双层路径永不命中）。
- 12 个模块改用 `bridge_root()`（`bc`/`diag`/`cache`/`ip_snapshot`/`changeset`/`objtree`/
  `verify_roundtrip`/`update_blocks`/`rebuild`/`task` …）：以前平铺后 `parents[2]` 会落到
  `.dsh\skills`，日志和工程副本被写进技能包目录。
- 新增 `tools/tia_paths.py`（工具根一份）+ 导入侧三级回溯，`tools/<子目录>/x.py` 直接跑不再
  `ModuleNotFoundError: tia_paths`（`objtree`/`diag`/`changeset` 以前只能从 `scripts/` 跑）。

### 修复（假绿色 / 会崩的判定）
- `rebuild.py`：`--no-compile` 不再打印"重建成功（编译 0 error）"，并在 `build.json` 写
  `"compiled": false`；`:221` 的 2 元组降级导致 `ValueError` 吞掉真失败原因，已改回 3 元组。
- `write_points.py`：重复块体的行号按顺序游标取（以前 `text.index` 只取第一次出现，报错行号整体偏移）；
  `END_*` 按类型配对弹栈，同行 `END_IF … IF …` 不再先把栈搞乱；DB 成员也进报告。
- `task.py`：控制台 `✓/✗` 在 GBK 下抛 `UnicodeEncodeError`（崩溃的退出码 1 与"有缺漏"撞车）→
  stdout/stderr `errors="replace"`；看板排序混排 `TypeError`、发号 `+= 1` 撞号，一并修。
- `scl_lint.py`：同文件内被调用两次的块不再误报"未被调用"；`VAR_TEMP` 的 `Array` 判定改大小写无关。
- `verify_roundtrip.py`：`source_group_for` 的 NameError（所有外部源都导不进、验收恒红）已修。
- `objtree.py --refresh` 时缓存 key 恒 `None`、从不写缓存，已修。
- `selftest.py`：`skip` 不再算通过（以前 3 个跳过被谎报成 27/27）；超时记 FAIL 而不是炸整轮；
  样本与 docsearch 索引按"向上找"解析（工作区 `work/docsearch`、`<TIA_SKILL>/v5-data/docsearch`
  两种位置都认），现在**两种布局都是 30/30、零跳过**。

### 清理
- 删掉交付目录里 4 个已被 `tools/` 取代的旧副本（`s7dcl_lint.py`/`compile_diag.py`/
  `build_self_index.py`/`search_self.py`）与 `__pycache__`/样本目录，避免"改一处、三份不同步"。

### 验证
- 包内 `scripts/selftest.py` **30/30**、工作区 `tools/selftest.py` **30/30**、`tests/run_golden.py` **2/2**；
  新增 3 个用例专门盯这次的三条改动（两侧码表、`stage-table` 里有人在产 `export_verify`）；
- `s7dcl_lint.py --selftest` **11/11**、`compile_diag.py --demo` PASS、`package_check.py` 0 错误/2 警告；
- `task.py audit` 46 项全通过、R1–R5 全绿；186 个真实 `.s7dcl` 语料 **error 0**；
- `lad_lint.py` 跑 38 段夹具：`error 0 / warn 0`，15 条 `SEM002` info（与旧版一致）；
  同一份程序两侧输出的电气码完全一致（合并去重后不重复计数）；
- `verify_gate export-check` 端到端：→ `[RECORD] export_verify = PASS`，
  `check-deliverable --require lint export_verify` 只剩 `lint: MISSING`；
- `v5\check.py` 重冻后现场与基线完全一致。

## [1.2.2] — 2026-11-30

体检：修"随包布局跑不起来"的路径假设，并把一批过时的事实改回真实现场。

### 修复
- `scripts/selftest.py` **两种布局都能跑**：工作区（工具在 `tools/<子目录>/x.py`）与随包（工具平铺在 `scripts/` 目录下）。
  以前在技能包里直接跑是 **14/27**，13 项"退出码 2"全是不存在的 `tools/…` 路径；现在两种布局都 **27/27**。
  随包布局也不再往包内写示例图（改落 `%TEMP%\tia_selftest`），否则每自检一次包里就多两张图。
  同一份脚本已同步 `bridge/tools/selftest.py`，两边行为一致。
- 自检子进程加 `PYTHONDONTWRITEBYTECODE=1`：以前每跑一次包里就多一坨 `scripts/__pycache__`（这次复查又长出 5 个 .pyc），现在连跑两次仍是 0 个。

### 更正（过时内容）
- `references/tooling.md` §14：`D:\DeepSeek\PLC-Assistant` 已并入 `<TIA_SKILL>\v5\plc-assistant` 且那里**没有 `.git`**。
  版本管理改写成现在真正在用的三层：冻结基线 `v5\check.py` / 动手前 `work\_backup\` 快照 / 工程级 `vci_export --zap`。
- `references/hard-rules.md`：MCP 服务器与助手代码路径改指 `<TIA_SKILL>\v5\…`（旧路径随搬盘已不存在）。
- `references/pitfalls.md`：`PLC知识库` 的实际读取路径改 `v5\plc-assistant\knowledge`。
- `references/tools-local.md`：`task.py add` 用法改成真实签名（标题是位置参数、选项是 `--prio` 不是 `--priority`）；
  `bridge\scripts/task.py` → 包内 `scripts/task.py`；LAD 验证样本改包内 `tests/fixtures/`。
- `scripts/README.md`：新增 §十六（导入前闸 `s7dcl_lint.py` / 编译诊断归并 `compile_diag.py` / 自有语料 `build_self_index.py`+`search_self.py`）；
  工具表补齐这三个；自检项数 22 → 27。
- `tests/run_golden.py`：docstring 里的 `tests/golden/` 路径改正（目录早已拍平成 `tests/`）。
- `SKILL.md`：注明现行冻结基线在 `D:\DeepSeek\TIA-Skill\v5`；`<TIA_SKILL>` 占位符说明改成现状。

### 清理
- 删掉包内运行产物：`work/selftest/*.png|*.svg`、`work/openness_bc.log`、`scripts/__pycache__`（可再生，不属于交付物）。

### 验证
- 随包 `scripts/selftest.py` → **27/27**；工作区 `tools/selftest.py` → **27/27**
- `tests/run_golden.py` → **2/2**；`s7dcl_lint.py --selftest` → **11/11**；`compile_diag.py --demo` → PASS
- `task.py audit` → 结论：干净；`package_check.py` → 0 错误 / 2 警告（历史记录里的绝对路径，非本包新增）

## [1.2.1] — 2026-11-25

把"包里有、主流程不用"的四件工具接进主流程（六方向清单的第一批）：

### 新增
- `scripts/vci_export.py` 默认读 `tia.json`：按清单里的 `exportFormats` 决定每块导出格式；
  清单要求的格式该块不支持时判「格式漂移」，`--strict-format` 直接退出 6。
  另加 `--self-test`（清单查找 / 格式挑法 / 块分类，全程不碰 TIA）。
- `plugin.json` 的 `skills` 字段补齐 `skills/` 下 4 个子技能（此前只注册了 `SKILL.md`，
  等于模块化子技能写好了却没人能按需加载）。

### 修复
- `scripts/vci_export.py`：先解析「导哪个工程、按什么格式」，再连 Openness。
  以前在没装 Openness 的机器上，连"没给 --project"都会被 `clr` 导入失败盖掉，看不到真正的错。
- `bridge/tools/git/vci_export.py` 与技能包版本对齐：此前落后一版，缺 `--sd` 的退出码 5 与 `sd_fail` 汇总，
  同一个命令在两个包里行为不同。
- `scripts/selftest.py` 增 1 项（21 → 22）；`bridge/tools/selftest.py` 增 1 项（26 → 27）。

## [1.2.0] — 2026-11-24

v4 / v4.1 架构演进与精修版：

### 新增
- `skills/` 模块化子技能（`lad-scl-coding.md`、`dual-axis-motion.md`、`openness-mcp-vci.md`、`drive-startdrive-v90.md`），按场景按需加载。
- `scripts/verify_gate.py`：SemaPLC 式算法级防幻觉门禁（源码哈希变动自动作废旧绿灯 + 重试预算控制）。
- `scripts/tia_manifest.py`：项目级 `tia.json` 导出格式与 UTF-8 BOM 锁。
- `scripts/scl_lint.py` 新增 `--styleguide`（西门子 Programming Styleguide V2.1.0 五条规范）与 `--junit` CI 报告输出。
- `scripts/lad_to_scl.py` 展开常用标准功能框（`Move`/`Add`/`Sub`/`Mul`/`Div`/`TON`/`TOF`/`TP`/`TONR`/`Limit`/`Sel`）。
- `references/s7-decisions-deviations.md`：S7 语义决策与 IEC 61131-3 偏差清单。

### 修复（v4.1）
- `scripts/build_index.py` 与 `bridge/tools/docsearch/build_index.py` 合并为同字节统一版，支持 `--lang en` 自动落 `tia_help_en.db`。
- `scripts/tia_manifest.py` 与 `scripts/verify_gate.py` 自测改用 ACL 安全的 `_tempdir()`，消除受限 `%TEMP%` 假红。
- `scripts/selftest.py` 接入 v4 新增工具自检（18 项 → 21 项）；`skills/*.md` 明确跨目录命令前缀。

## [1.1.0] — 2026-11-23

投稿版：相对上一份上传的 1.0.6，合并 1.0.7–1.0.9 的全部改动，并补齐一条官方口径文档。

### 新增
- `references/official-sources.md` §8：**change-detection 官方四个 Provider**——`PlcChecksumProvider`（程序校验和）、
  `FingerprintProvider`（按 Code/Interface/Attributes/Comments 四个面给指纹）、`SafetySignatureProvider`（安全块签名）、
  `ObjectIdentifierProvider`（对象稳定 ID），以及配合 `ProjectBase.LastModified` 的粗筛顺序。
  这条把"导入必导出核对"从"自算哈希"升级为"按 TIA 语义定位到哪个块的哪个面变了"：
  给块加一行注释，指纹只报 `Comments` 面，其余三面不动——"改了什么"与"改没改"的区别。
- `plugin.json`：Agent Plugins 1.0 风格元数据（1.0.7 起），声明技能入口、依赖清单、平台与 TIA 版本，供技能市场上架识别。
- `evals/` 随包（`triggers.json` + `run_evals.py`，12 KiB）：技能触发用例自带，不依赖用户目录。
- `references/ci-git-workflow.md`：LAD 蓝图 + golden 回归 → 可进 CI 的四层流水线（导出 → 断言 → 编译 → 受控导入）。
- `scripts/scl_lint.py` 新增两条静态检查：非 ASCII 字符定位（跳过字符串/注释，报行/列/U+xxxx）、IEC/TIA 保留字作标识符。
- `scripts/update_blocks.py`：写前自动快照 + `--undo` 回滚最近一次写入/删除。
- `work/` 自带样本（约 348 KB），自检不再依赖外部工程。

### 变更
- **目录拍平成两级**（技能商店上传限制：只接受「根目录 / 二级目录 / 文件」，三级嵌套会被判「目录层级超限」拒收）：
  - `tests/golden/{run_golden.py,README.md}` → `tests/`；`tests/golden/cases/*.json` → `tests/*.json`；
    `tests/golden/fixtures/*.s7dcl` → `tests/*.s7dcl`。判定器 `CASES_DIR` 改为自身目录，包根边界上移一层。
  - `work/motion_sim/src/*.scl`（12 个设备模型源码）→ 包根 `motion_sim/`；`work/lad/*.xml` → `work/*.xml`。
    命令行也一并变短：`python tests/run_golden.py`、`scl_lint.py motion_sim/`。
- 全包**环境自适应**：新增 `scripts/tia_paths.py`，`export_report.py` / `hardware_snapshot.py` / `update_blocks.py`
  不再写死 Portal 安装路径，按 `TIA_PORTAL_DIR` → `%ProgramFiles%` → C–H 盘 → V21 兜底查找；
  `task.py` 工作区按 `TIA_BRIDGE_DIR` → `../TIA-Skill/bridge` → `../bridge` → 包自身 命中第一个真工作区。
- `scripts/task.py`：`rebuildable` 标记——帮助索引 2 条与 VCI 历史 1 条属可再生产物，缺了计入"可再生件待重建"，不再算缺漏。
- `scripts/selftest.py`：新增「独立包：无工作区、无外部 TIA-Skill」用例；docsearch 三条在缺索引时跳过而非失败。
- `scripts/package_check.py`：不再整体豁免 `scripts/*`（等于自己盖章），只留 `scripts/README.md`（文档示例）。
- `references/pitfalls.md`：删除混入的 38 条非 TIA 内容（视频剪辑/ffmpeg/Photoshop），只留 PLC 与双轴运动控制。
- `references/github-official-findings.md`：删掉"官方技能对本地非必需"的过时定性——change-detection 与核对铁律强相关。

### 修复（独立部署跑不起来的一串问题）
- `scripts/dimensions.json` 第 207 行 `"<TIA_SKILL>\plc-assistant/..."` 的 `\p` 是非法 JSON 转义，独立部署 `task.py audit` 直接 `JSONDecodeError`；已改 `/` 并全部换成包内相对路径。
- GBK 控制台（cmd.exe）下 `✓`/`✗` 触发 `UnicodeEncodeError` 整条命令崩掉；入口切 UTF-8 + replace。
- `vci_export.py --sd` 承诺的退出码 5 未生效；`review_check.py` A5 用了未去注释的源码导致漏报；跨脚本导入路径指向已改名的目录。均已修。
- 30 个脚本在 `python -W error::SyntaxWarning` 下全部通过。
- `scripts/package_check.py` 头部说明与实现不一致（写"SKILL.md 也要 BOM"，实际只查 `.s7dcl`），已对齐为实际口径。

### 验证
- `scripts/selftest.py` → **18/18**（含技能触发用例 12/12）；`tests/run_golden.py` → **2/2**；
  `scripts/package_check.py` → **0 错误 / 0 警告**。
- 包内（有 `../bridge`）：`task.py audit --strict` → 通过 63 / 缺失 0 / 可再生件待重建 3，结论：干净。
- 隔离验证：把 `USERPROFILE`/`HOME` 指到空目录（等价于用户目录下的旧技能副本不存在），
  上述四项自检结果不变，证明整包不依赖用户目录。

## [1.0.9] — 2026-11-23

### 变更
- `scripts/task.py`：工作区候选新增「包同级 `bridge/`」。原来只认 `../TIA-Skill/bridge`，放进总包
  `TIA_skill 2/{tia-portal-assistant,bridge}/` 这种布局时会被判定「无工作区」，22 条 `base=bridge`
  维度全部静默跳过、审计照样报干净——**假绿**。现在按 `TIA_BRIDGE_DIR` → `../TIA-Skill/bridge` →
  `../bridge` → 包自身 顺序命中第一个真工作区。
- `scripts/task.py` + `scripts/dimensions.json`：新增 `rebuildable` 标记。帮助索引 2 条
  (`doc.index.zh` / `doc.index.en`) 与 VCI 历史 1 条 (`tools.vci.repo`) 属可再生产物，缺了打印
  `~ … （可再生件未重建，见 README）` 并计入「可再生件待重建」，不再算缺漏；其余维度仍严格。

- `bridge/tools/docsearch/build_index.py`：新增 `TIA_DOC_DB_DIR`，帮助索引可以放包外直接复用（`tia_help.db` /
  `tia_help_en.db`），不必为了检索把 700 MiB 塞回包；没设则仍落 `bridge/work/docsearch`。
- `evals/` 随包（`triggers.json` + `run_evals.py`，12 KiB），技能触发用例不再 SKIP；`run_evals.py` 的 SKILL.md 路径也不再写死用户目录（先取包内 `SKILL.md`，退 `~/.dsh/skills/tia-plc`）。
- `SKILL.md` description 补回两个关键词（**路由式改写时丢了**）：`HMI/WinCC 画面与变量绑定`、`分拣/传送带等工艺程序`。
  触发用例因此从 10/12 回到 12/12——这类「描述漏词导致技能不加载」只有 evals 能抓到。

### 验证
- 包内（`../bridge` 存在）：`audit --strict` → 通过 63 / 缺失 0 / 可再生件待重建 3，结论：干净
- 独立副本（周围无工作区）：`audit --strict` → 通过 66 / 缺失 0，结论：干净
- `selftest.py` 18/18（含「技能触发用例」不再跳过）、`tests/run_golden.py` 2/2、`package_check.py` 0 错误 / 0 警告
- `evals/run_evals.py` → 12/12 条与预期一致；`TIA_DOC_DB_DIR` 指向母项目索引检索「定时器」命中正常

## [1.0.8] — 2026-11-23

### 修复（独立部署跑不起来的一串问题）
- `scripts/dimensions.json`：第 207 行 `"<TIA_SKILL>\plc-assistant/..."` 的 `\p` 是**非法 JSON 转义**，独立部署跑 `task.py audit` 直接 `JSONDecodeError`；本机一直没暴露，是因为 `task.py` 读到的是隔壁完整 TIA-Skill 副本里的 dimensions.json。已改成 `/`，同时把 66 条路径全部改成包内相对路径（`export_report.py` → `scripts/export_report.py`，`tools/README.md` → `scripts/README.md`）。
- `scripts/task.py`：`_rel()` 现在会展开 `<SKILL_DIR>` / `<TIA_SKILL>` 占位符，并按「ROOT → 包根 → 包内 scripts/」三级查找；新增 `"base": "bridge"` 标记（22 条），没有工作区时这些维度显示**跳过**而不是**缺失**——独立部署从「通过 7 / 缺失 59」变成「通过 66 / 缺失 0」。
- `scripts/task.py`：R2（回归基线）在包内不含 `work/motion_sim/tools` 时不再报缺基线（规则不适用）。
- `scripts/task.py`：GBK 控制台（cmd.exe 默认代码页）下打印 `✓`/`✗` 会 `UnicodeEncodeError` 整条命令崩掉；入口处把 stdout/stderr 切成 UTF-8 + replace，不设 `PYTHONIOENCODING` 也能跑。
- `scripts/task.py`：R5 改为只检查 SKILL.md 里引用的**包内相对**路径；绝对路径属写文档那台机器的环境、`work/` 与 `交付/` 属工作区产物，都不再误报。
- **新增 `scripts/tia_paths.py`**：`export_report.py`、`hardware_snapshot.py`、`update_blocks.py` 不再写死 `D:\Program Files\Siemens\Automation\Portal V21`，统一按「`TIA_PORTAL_DIR` → `%ProgramFiles%` / `%ProgramFiles(x86)%` → C–H 盘 Program Files → V21 兜底」查找 Openness 的 `PublicAPI\Vxx\net48`。
- `scripts/build_index.py` / `scripts/scan_new.py`：帮助语料兜底改为 `%ProgramFiles%` 推导，扫描跳过表改为 `%SystemDrive%` + 目录名匹配，脚本里不再出现盘符字面量。
- `scripts/tasks.json`：7 条 evidence 从已不存在的 `D:\DeepSeek\TIA-Openness-Bridge\...` 改为工作区相对路径（`work/motion_sim/...`、`交付/motion_sim/...`）。
- `scripts/update_blocks.py` / `scripts/ip_snapshot.py` / `scripts/build_index.py`：docstring 与示例里的旧路径、以及 `\V21` `\Siemens` 这类非法转义一并修掉，`python -W error::SyntaxWarning` 下 30 个脚本全部通过。

### 变更
- `scripts/selftest.py`：`Case` 支持 `env` 覆盖；新增用例「任务看板审计（独立包：无工作区、无外部 TIA-Skill）」，专门盯 dimensions.json 的独立部署；docsearch 三条用例在缺索引时**跳过**（索引是外部大件，不该算失败）。
- `scripts/package_check.py`：不再整体豁免 `scripts/*`（那等于自己给自己盖章），只保留 `scripts/README.md`（文档示例）；收紧后顺带查出并修掉了 6 处脚本内绝对路径。

### 验证
- `python scripts/selftest.py` → **18/18 通过**（新增 1 项）。
- `python scripts/package_check.py` → **0 错误 / 0 警告**（豁免收紧后仍成立）。
- `python tests/run_golden.py` → **2/2 通过**。
- 独立副本（把包单独拷走、没有隔壁 TIA-Skill、没有工作区）：`task.py audit --strict` → 66/66 干净、退出码 0。

## [1.0.7] — 2026-11-23

### 新增
- `plugin.json`：Agent Plugins 1.0 风格的插件元数据，声明技能入口、依赖清单、平台与 TIA 版本，便于被技能市场或"上传技能"直接识别安装。
- `CHANGELOG.md`：本文件，开始记录版本变更。
- `update_blocks.py` 新增写前自动快照与 `--undo` 撤销：每次写入/删除块前把原块导出到 `work/_undo/<时间戳>/`，`--undo` 可回滚最近一次操作（详见脚本 `--help`）。

### 修复
- `vci_export.py`：`--sd` 承诺的退出码 5 之前未生效，现有一块不支持 SIMATIC SD 即返回 5（优先级高于 git/zap 的失败码）。
- `review_check.py`：A5（模式切换未清输出）检查窗口误用未去注释的源码，改为使用去注释后的代码行，避免注释里"无需复位"造成漏报。
- `vci_export.py` / `verify_roundtrip.py` / `rebuild.py` / `update_blocks.py`：跨脚本导入路径仍指向旧的 `scl/`、`openness/` 子目录，改为同级目录导入；修复后 `_bc()` 面包屑/看门狗不再静默降级成空壳。

### 变更
- `references/pitfalls.md`：删除混入的 38 条与 TIA/PLC 无关的视频剪辑/ffmpeg/Photoshop 踩坑（151→65 行），只保留 PLC 侧与双轴运动控制两节。
- `selftest.py`：所有用例补 `scripts/` 前缀（此前子进程 cwd 为包根、找不到脚本导致 13 项失败）；样本改为包内 `work/` 优先，外部 `TIA-Skill` 用环境变量 `TIA_SKILL_DIR` 兜底。
- `task.py` / `build_index.py` / `export_report.py` / `ip_snapshot.py`：去掉写死的旧机绝对路径，改为环境变量（`TIA_BRIDGE_DIR` / `TIA_SKILL_DIR` / `TIA_PORTAL_DIR`）+ 自动探测 + 包内回退。
- `scl_lint.py`：补非 ASCII 字符定位（跳过字符串与注释）与保留字作标识符两条静态检查。
- 新增 `work/` 样本目录（约 348 KB），使自检自包含。

### 新增文档
- `references/ci-git-workflow.md`：把 LAD 蓝图 + golden 回归升级为可进 CI 的四层流水线。

### 验证
- `selftest.py`：17/17 通过（需 `pip install -r requirements.txt`）。
- `package_check.py`：0 错误 / 0 警告。
- `tests/run_golden.py`：2/2 通过。

## [1.0.6] — 2026-11-22

- 基线版本（此前变更未逐条记录）。
