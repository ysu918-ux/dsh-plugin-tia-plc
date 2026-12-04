# 本地自建工具：检索/出图/看板/SCL 检查（§17 §18 §20 §21 拆出，2026-11-17）

> 本文件是 `SKILL.md` 的深入阅读部分，只在需要时读。主文件里的编号保持不变。

## 17. TIA 帮助全文检索（本地，2026-11-16 起用这个，别再靠猜）

问「这个指令怎么用 / 参数什么意思 / 这条报错什么条件」时，**先查本地帮助，不要编**。
西门子帮助全文已在本地建好索引，秒级可查、可看命中片段、可直接读整页正文。

```bat
cd /d D:\DeepSeek\TIA-Skill\bridge\tools\docsearch
python search.py "TON 定时器"                        :: 多个词是 AND
python search.py "PROFINET 设备名 分配" --limit 5
python search.py "SCL FOR 循环" --book ProgSCL       :: 按书名过滤
python search.py "PROFINET 设备名 分配" --limit 5 --read 2   :: 读第 2 条整页正文
python search.py "MC_Power" --json                   :: 机读
python search.py "trace configuration"               :: 纯英文自动查 en-US 库
python search.py "运动控制 仿真轴" --lang both        :: 中英合并，行尾带 [zh-CN]/[en-US]
```

- 索引文件：中文 `work\docsearch\tia_help.db`（381 MB）、英文 `work\docsearch\tia_help_en.db`（424 MB），都已建好
- 规模：中文 **146,975 页 / 739 本**；英文 **165,408 页 / 850 本**（英文反而更全，新功能先有英文）
- 重建（只在换 TIA 版本时）：`python build_index.py --langs zh-CN --db ...\tia_help.db --rebuild`，en-US 同理，各约 2 分钟
- 中文没有分词器，入库时汉字逐字切开、查询时同样切词后包短语，所以「定时」「定时器」「保持型定时器」都命中；显示时把多余空格去回去
- 坑（已修，改代码时别再犯）：zip 内页路径是 `<书ID>/<页>.htm`，而索引里存的是 `zh-CN/<书>/<书ID>/<页>.htm`，读整页要剥前缀；snippet 里的换行要统一折叠

## 18. 梯形图出图

> 要**读逻辑**（不是看图）用 `python scripts/lad_fold.py 块.xml [--net N]`：折成 `·` / `+` / `NOT` 表达式 + 读/写清单，比图省 token，也能直接贴进 diff。（取反用 `NOT` 而不是 `¬`：中文 Windows 的 GBK 控制台编不出 `¬`，2026-11-30 实测崩过）

> **铁律：默认不出图。** 只有用户明确说「出张图 / 画出来 / 给我看看 / 截图」时才渲染。
> **不要**把渲染图塞进默认交付，**不要**"为了自查"自行出图——渲染要跑一遍、贴图进对话还要按图计 token，用户明确要求过省这笔钱。
> 用户要图时：单段用 `--net N` 只出那一张，别整块 38 段一起出。
> **自查不要靠图**（我看 PNG 是凭像素猜，逐段核对必漏、还费 token）。自查用同目录的
> `python lad_lint.py 块.xml`——纯文本结构检查：未接电源轨、梯级断开、线圈无驱动、
> 操作数缺失、触点接常量、双线圈、功能块未使能、参数未赋值、梯级死路。有 error 退出码=1，能直接进门禁。
> 它与 `s7dcl_lint.py`（吃 .s7dcl 文本）**共用 `lad_rules.py`**：电气/语义 9 个码只有一份实现，同一份程序过两个工具码和措辞都一样，两份报告能直接合并去重。语义检查一律按 NETWORK 判（2026-11-30 之前两边口径相反：双线圈一个按段、一个按整文件）。文本阶段用 `s7dcl_lint`，导入导出后用 `lad_lint`；图结构独有的项（电源轨可达性、汇合块、使能）是 `GRA001–007`。
> 2026-11-30 起 `lad_lint` 只占纯文本结构，Pillow 改为按需导入：没装 Pillow 也能查结构（以前它在模块顶层 import 渲染器，缺 Pillow 一行都跑不了）。

`D:\DeepSeek\TIA-Skill\bridge\tools\lad\lad_render.py`（包内平铺为 `scripts/lad_render.py`）：把 Openness 导出的 LAD 块 XML（FlgNet v5）画成和 TIA 里长得像的梯形图，纯本地 Pillow 出图，不需要 cairosvg/graphviz。

```bat
cd /d D:\DeepSeek\TIA-Skill\bridge\tools\lad
python lad_render.py 块.xml -o 输出目录              :: 整块
python lad_render.py 块.xml --net 5                  :: 只出第 5 段（默认优先这个）
python lad_render.py 块.xml --split --format png     :: 每段一张
```

**用户要图时怎么给**：出 PNG，路径按 `D:\DeepSeek\<项目>\交付\` 放，对话里贴图并标清段号；
如果用户只是要"看逻辑"而不是要图，用文字/表格复述，别默认出图。

支持的元件：Contact（含 `Negated` 取反）/ Coil / SCoil / RCoil / PBox 边沿 / TON 等定时器 / Move、Add、Ge、Rl 等通用方框 / Call（块名 + 背景 DB + `:=` 输入、`=>` 输出）。
版面：竖线是电源轨；列号=从电源轨的最长路径深度；**主链走中间一行，并联支路往上叠（row -1、-2…），汇合点用 `O`/`A` 竖条连接**（顶部标 `≥1` / `&`），和 TIA 的画法一致。梯级顺序按 XML 出现顺序。
已知边界：并联再套并联（三层以上）时支路行可能略挤，但仍不重叠；DB、变量表这类 XML 没有 FlgNet，解析结果 0 段（不报错）。
验证样本：包内 `tests/fixtures/Tgp_Boolean_LAD.xml`（真 OR 块）+ `work\lad_or\test_nested.xml`（自造"并联套串联"，现场工作区）。
说明文档：`<TIA_SKILL>\bridge\tools\README.md`。

## 20. 任务看板 + 缺漏审计（2026-11-16 建，自己发现"还缺什么"）

用户的要求是**别靠我临时想起来**还欠什么。工具是包内 `scripts/task.py`（现场在 `bridge\tools\tasks\task.py`），任务库 `scripts/tasks.json`，覆盖维度 `scripts/dimensions.json`。

```bash
python D:\DeepSeek\TIA-Skill\bridge\tools\tasks\task.py audit          # 审计：任务 + 覆盖维度 + 规则
python D:\DeepSeek\TIA-Skill\bridge\tools\tasks\task.py audit --strict  # 有缺漏退出码 1，可挂到交付前
python D:\DeepSeek\TIA-Skill\bridge\tools\tasks\task.py board         # 生成 D:\DeepSeek\TIA-Skill\bridge\交付\tasks\任务看板.md
python ... task.py list / add / start / done / block / note
```

### 20.1 三部分各管什么
- **任务（Txxx）**：`status` 取 `todo/doing/done/blocked`，`area` 取 `docsearch/lad/net/sim/openness/skill/doc`，`evidence` 记证据（命令、图、日志）。
- **覆盖维度（46 条，随做随加）**：每条是一个**可机检的事实**，`check` 支持 `file`（存在）、`dir_has_files`（目录非空）、`file_contains`、`grep`（正则在文件里命中 N 次）。不通过的自动列出——这就是"缺漏"。
- **规则（R1–R5）**：
  - R1 设备块无用例：`src/*.scl` 里的 `FUNCTION_BLOCK`，其实例 DB 有没有出现在 `run_tests.py`。
  - R2 回归基线：`work\motion_sim\tools\last_run.json` 是否全绿（用例一跑就写）。
  - R3 交付文档新鲜度：交付文档比源码旧就报。
  - R4 代码里的 TODO/FIXME（跳过工具自身与示例）。
  - R5 技能里引用的 `D:\DeepSeek\...` 绝对路径是否还存在（模板路径 `<项目>`、以及"归档/存档/历史"句子里的路径自动跳过）。

### 20.2 加东西的正确姿势
- 新做一件事 → `task.py add "标题" --area ... --prio N`（标题是位置参数）；做完 `task.py done T0xx --evidence ...`。
- 新想到一个"应该有但没有"的东西 → 在 `dimensions.json` 加一条可机检的 `check`，**别只写进任务**：任务会做完，维度不会。
- 维度必须**可机检**（文件/目录/正则），不接受"我知道它该有"这种主观条目。

### 20.3 它对测试台干的第一件好事
基线第一次连跑就抓到 `TC11` 偏差从 0.18 mm 涨到 16.14 mm，追下去是**负载模型位置没被复位**；修复位时又发现真正的原因：`GenerateBlocksFromExternalSource` **是从项目里存的那份外部源再生成**，只删块不重导源，块根本不会变。正确顺序是
`DeletePlcBlock` → `DeletePlcExternalSource` → `ImportPlcExternalSource` → `GenerateBlocksFromExternalSource`，
**四处缺一不可**；验证要用 `ExportAsDocuments` 导出 `.s7dcl` 看代码里到底有没有那行。

### 20.4 测试台自身的坑：API 读延迟会伪装成"不同步"
`TC11` 判 |actX-actY| ≤ 1 mm，但每次 `ReadFloat` 要过一遍 API（毫秒级），两轴一前一后读，运动中的差值被读延迟放大到 9 mm，看起来像模型不同步。正确写法：**夹一次读数** `x1 → y → x2`，只有 `|x2-x1| < 0.3` 才认这个采样，并用 `(x1+x2)/2` 跟 y 比。改完连跑 4 遍都是 14/14。
一般规律：**用 API 采样的测试，判据里必须扣掉采样本身的耗时**，否则测的是 Python 的调度而不是 PLC。

**看门狗（无人值守必开）**：Openness 调用是同步 .NET Remoting，TIA 弹模态框时**永远不返回**，
也无法从外部取消。`update_blocks.py` / `vci_export.py` 默认 `--timeout 300`（单次调用），超时写
`!! WATCHDOG <调用> 超过 Ns 未返回` 并硬退出**退出码 9**；`--no-timeout` 只在交互式调试时用。
自检：`python scripts/bc.py --watchdog-demo 1` 应在 1 秒后退出码 9。

## 21. SCL 静态检查 + 四步法刷新块（2026-11-17 落地）

### 21.1 `scl_lint.py` —— 编译 0 error 不等于程序对
```bash
python scripts/scl_lint.py <文件或目录> [--json]
```
查编译器放过、但逻辑上仍然可能错的 8 类（核心规则共 14 条，另 6 条管编码/绝对地址/空分支/保留字）：除零（`/ 0`、`MOD 0`）、`RUNTIME()` 缺 `MEM :=`（error）；
REAL 用 `=`/`<>` 精确比较、`CASE` 缺 `ELSE`、变量"读在写之前"、自赋值 `#x := #x;`（warn）；
`REAL_TO_INT/DINT` 截断、声明未使用（info）。有 error 时退出码 1，可当门禁。
写成这个工具的动机：`DB_Axis.rDt=0` 那次——编译 0 error、卡也出了、块压根没被调用。
另外查编码：**含非 ASCII（中文注释/块名）却没有 UTF-8 BOM 的 `.scl` 报 warn**——TIA 会按 GBK 读成乱码、常报莫须有的语法错。纯 ASCII 不带 BOM 合法。

### 21.2 `update_blocks.py` —— 一条命令走完四步
```bash
python scripts/update_blocks.py \
  --project D:/.../SimBench.ap21 --device PLC_1 --scl D:/.../motion_sim/src \
  [--expect "bReset := #bReset"] [--show-export] [--allow-unchanged] [--dry-run] \
  [--hash-store <json>] [--no-hash-check] [--force]
```
内部就是 `删块 → 删源 → 重导源 → 生成 → 校验 → 编译 → 保存`，三道闸：
- `--expect "代码片段"`：`ExportAsDocuments` 导一份 `.s7dcl`，校验那行真的进了块里；
- **读侧哈希闸**（T030）：动手前把读到的块与上次记录比，对不上 = 项目被外部改过（TIA 里手改 / 别的脚本），
  **直接退出码 3 拒写**——否则"删块+重导"会把人家改动冲掉。记录在 `<工程>/../../block_hashes.json`；
  首次接入 `--no-hash-check`，确认是自己改的就 `--force` 越过（成功后写回新哈希，失败不写）。
- **写侧哈希闸**：改前/改后各算一次块内容 sha256，打 `~ 旧 → 新`；块没变就报 `= **未变**` 并以**退出码 2** 结束（`--allow-unchanged` 放行）。
  这条挡的是"工具说 success、块却没动"——踩过两次。
实测读侧闸（2026-11-17）：把 `FB_ServoSim` 的记录改成 `deadbeefdeadbeef` → `! … ← 记录之后被改过`、退出码 3；`--force` 后继续并重新记录 12 块。
两个实现要点：①生成顺序 `FB/FC → 实例 DB → OB`，且要**多轮重试**（FB 之间还有多背景依赖，
第一轮必然有几个失败）；②删除顺序反过来，先 DB 再 OB 再 FB，否则会被引用挡住。
前置条件：TIA 界面里不能开着同一个工程（headless 打开会报"已被用户 Administrator 打开"）。

三个踩过的实现坑（2026-11-17）：
1. **相对路径静默失败**：`CreateFromFile` 按 TIA 进程 cwd 解析，传相对路径报
   `Error when calling method 'Create'`（**无 InnerException**）。脚本内已 `Path(args.scl).resolve()`。
2. **批量删完再批量导入会全失败**：改成逐文件"删块 → 删源 → 重导"就稳。
3. **删源要确认真的没了**：删不掉就重导同名源会撞 `The name is not unique.`；`delete_source` 现在删完会复查。
实测：12 个块刷新 → 编译 0 error → 出卡 74 文件 → 重启实例 → **14/14 全过**。

**快速通道**：先读 `FingerprintProvider`（0.01 s/块）再决定要不要导出，配合 `block_hashes.json` 里的
`{hash, fp, src}` 判断“源码 + 工程都没变”，整文件跳过（SimBench 实测 36.7 s → 22.7 s）。
**指纹必须在编译之后取**，否则 `Code/ProgramCode` 每次都变，通道永不触发。

**护栏**：默认只准动本仓库内的工程（路径锁，越界 rc=1），外部工程要 `--allow-outside`；
编译默认最多 5 次（`--max-compile`），不无限重试。

### 21.3 `write_points.py` —— 谁写了这个变量
```bash
python scripts/write_points.py <文件或目录> [--var X] [--json]
```
列每个变量的写点/读点行号，挑出"多写点（同一逻辑路径写两次）、只读没人写、只写没人读"。
判"同一路径"要按 `IF/CASE` 分支签名比，否则平级 IF 会被误报；`RUNTIME(MEM := #x)` 算写，`Pin := #x` 算读。
第一次跑就抓到 `FB_ServoSim.rVelPrev` 是死变量（加速度限幅搬进轨迹后的残留），删掉后刷新、出卡、重启，14/14 不变。

**变量表 / UDT 也要导**：只导块会漏符号名，导回来编译不过。现在默认导出
`TagTable_<名>.xml` / `Type_<名>.xml`。`ExportObject` 的目标目录**必须是 workspace 根目录本身**
（给子目录会报 `Error when calling method 'ExportObject'`，且没有 InnerException）；变量表只有 `SimaticML`。

**归档 `.zap`**：`--zap` 把整个工程归档到 `<工程目录>/../archive/<工程名>_<时间戳>.zap`。
硬件组态没有文本形态，VCI 管不到，发布版本必须留一份归档。坑：有未保存改动时 `Archive` 会失败（先 `Save()`）；
`Archive` 写出的文件名不带扩展名，要自己改成 `.zap`。

**workspace 每次都重建**：复用工程里保存的 workspace 再 `ExportObject` 会报
`Error when calling method 'ExportObject'`（映射已指向那些对象）→ 先 `ws.Delete()` 再 `Create`。

### 21.5 `scripts/vci_export.py` —— 工程级的 `git diff`
```bash
python scripts/vci_export.py \
  [--project D:/.../SimBench.ap21] --device PLC_1 [--list-formats] [--no-commit] \
  [--manifest tia.json] [--strict-format]
```
**`--project` 可以不写**：不给就读 `tia.json` 里的 `project`（相对路径按清单所在目录解析）。
`tia.json` 在 当前目录 / 工程目录 / 上一级 里自动找（`tia_manifest.py init` 落一份）。
清单里的 `exportFormats` 决定每块导成什么格式：该块不支持清单要求的格式时判**格式漂移**
（打 `! 格式漂移：块名（DB）清单要求 SimaticSD…`），`--strict-format` 直接退出码 6。
`--self-test` 可以离线验清单查找/格式挑法，不需要 TIA。
用 TIA 的 VCI 把每个块导成**一个文本文件**（SCL 块 → `.scl`；DB/LAD → `.s7dcl` + `.s7res`），首次自动 `git init`，
之后每次跑一个 commit，`git show` 就能看到"哪个块改了几行"。只导出、不回写；改程序仍走 21.2。
坑：①`ExportObject` 第二个参数名叫 relativeWorkspaceDirectoryPath，**必须给绝对** DirectoryInfo（相对路径报
`cannot be a relative path`）；②拿接口 `project.GetService[VersionControlInterface]()`，中文界面下
`WorkspaceGroup.Name` 是「版本控制接口」；③workspace 存在工程里，同名复用、没有就 `Create(name, DirectoryInfo(root))`。
实测：SimBench 15 块 → 17 文件；加一行注释再导，`git show` 正好 1 insertion，删掉再导 1 deletion。


### 21.5b 全线 SIMATIC SD（`vci_export.py --sd`）

默认 `SCL > SimaticSD > SimaticML` 的结果是"SCL 块文本、LAD 块 XML"。`--sd` 让每一块都走 `SimaticSD`：
LAD 也是人能读的文本（`RUNG wire#powerrail` / `Contact( "X" )` / `S_Coil( #Y )` / `END_RUNG`），
块标题/网络标题/注释落在同名 `.s7res`。**有一块不支持 SD 就退出码 5**，不许悄悄退回 XML。
实测 SimBench 14/14 块（含 LAD 块 `FB_SortByHeight`）。导出前先删同名旧文件，否则 `ExportAsDocuments` 抛异常。

### 21.4 `scripts/export_report.py` —— 交付的块表/变量表/IO 表别手写

```bash
python scripts/export_report.py --project <ap21> --device PLC_1 --out <交付目录>
```
一条命令读出块表（分组/名称/号/类型/语言/修改时间）、变量表、`%I/%Q` 地址表，写 `工程清单.md` + 三个 CSV（带 BOM，Excel 直接开）。
实测 SimBench：块 14 / 变量 25 / IO 25。

`--budget N`（默认 400 行/表，0 = 不限）：markdown 每张表超预算就**整表省略**并指到 CSV，不截断（截断的表看着像全量，最容易骗人）。CSV 永远全量。实测：默认 85 行；`--budget 5` → 21 行、三张表各一条省略说明，CSV 仍 15/26/26 行。
坑：①`Projects.Open()` 要 `System.IO.FileInfo`，不能传 pathlib 路径；②`MultilingualText` 的 `str()` 只给类型名，必须遍历 `Items`，条目成员是 `Language` + `Text`（不是 `Culture`）。

### 21.4b F 签名进清单（同为 `export_report.py`）

块表多了 **F 签名**列：非 F 块留 `—`；`SafetySignatureProvider` 取不到时也不报错。
**空签名是合法状态**（未编译 / 编译后又改动），不能当失败判；要确认安全程序没被改，看签名前后是否一致。
工程里没有 F 块时文末会写"本工程没有 F 块（全部签名为空，属正常）"。

## 22. 一条命令重建工程（`scripts/rebuild.py`，2026-11-17）

`python scripts/rebuild.py --spec work/motion_sim/project.spec.json`：按 spec 复制模板工程 →
删块删源 → 灌 `src/*.scl` → 多轮生成 → 编译 → 保存，产物 `<out>/<工程名>` + `build.json`。

spec 里 `template` 必填（G2 从零建 + 硬件编译跑不通，只能从能出卡的工程复制）；`sources` 取 `.scl`；
可选 `tagTables` / `types` 导 VCI 那套 XML。

实测：12 个源 → `error=0`、1 分半、`build.json` 的 12 个块哈希与原工程**逐个相同**。
这才是"文本能重建工程"的硬证据——比"编译 0 error"强。

