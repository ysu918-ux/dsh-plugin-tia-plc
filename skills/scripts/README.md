# TIA 本地工具（不依赖任何付费插件）

一组纯本地工具（Python + 少量 PowerShell），Windows + TIA Portal V21 上实测可用，不依赖付费插件或云服务。

> **路径说明**：所有脚本平铺在本目录（`scripts/`），下文命令都在这里执行。示例里的 `work/motion_sim/...` 是样本工程路径、`D:\Program Files\Siemens\...` 是 TIA 安装路径，换成自己的即可；帮助检索的索引需在本机首次建（`build_index.py`）。lint / render / 检查类纯算法脚本不依赖这些路径，开箱即用。

---

## 一、docsearch —— TIA 帮助全文检索

把 `D:\Program Files\Siemens\Automation\Portal V21\Help\zh-CN\*.zip`（739 本中文帮助书）
解成一份 SQLite FTS5 索引，本地秒查，可看命中片段、也可直接读整页正文。

- 索引：`<TIA_DOC_DB_DIR>\tia_help.db`（默认 `..\..\bridge\work\docsearch\`，约 381 MB；本包不自带，首次跑 `build_index.py` 生成）
- 规模：**146,975 页 / 739 本书**，建库约 2 分钟
- 现在索引已建好，平时不用重建

```bat
cd /d <SKILL_DIR>\scripts

:: 查（多个词是 AND）
python search.py "TON 定时器"
python search.py "PROFINET 设备名 分配" --limit 5
python search.py "SCL FOR 循环" --book ProgSCL
python search.py "trace configuration"            # 纯英文 → 自动查 en-US 库
python search.py "运动控制 仿真轴" --lang both      # 中英两库合并（命中行带 [zh-CN]/[en-US]）

:: 看第 N 条命中的整页正文
python search.py "PROFINET 设备名 分配" --limit 5 --read 2

:: 机读
python search.py "运动控制 MC_Power" --json
```

重建索引（只有换 TIA 版本或想换语言时才需要）：

```bat
python build_index.py                     :: 默认 zh-CN
python build_index.py --langs zh-CN,en-US :: 中英一起
```

中文分词做法：入库时把汉字逐字切开（unicode61 分词器不认识中文），
查询时同样切词再包成短语，所以「定时」「定时器」「保持型定时器」都能命中；
显示时再把多余空格去掉。

---

## 二、lad_render —— 梯形图渲染（FlgNet XML → SVG / PNG）

把 Openness 导出的 LAD 块 XML（不含命名空间的 FlgNet v5）画成和 TIA 里长得像的梯形图。

```bat
cd /d <SKILL_DIR>\scripts

:: 整块
python lad_render.py 块.xml -o 输出目录

:: 只画第 3 段
python lad_render.py 块.xml --net 3

:: 每段一张图（大块推荐）
python lad_render.py 块.xml --split -o 输出目录 --format png
```

支持的元件与画法：

| FlgNet | 画法 |
|---|---|
| `Contact`（含 `Negated`） | 常开 `-| |-` / 常闭 `-|/|-`，操作数写在符号上方 |
| `Coil` / `SCoil` / `RCoil` | `-( )-` / `-(S)-` / `-(R)-` |
| `PBox` | 脉冲边沿小方框 `[P]` |
| `O` / `A` | OR / AND 汇合条：竖线 + 顶部 `≥1` / `&` 标注 |
| `TON` / `Move` / `Add` / `Ge` / `Rl` … | 方框，框内逐行写引脚赋值 `PT := T#1s` |
| `Call`（FB/FC 调用） | 方框，首行块名，次行背景 DB，参数 `启动 := SB1_启动`、`灯组输出 => 灯组` |

版面规则：

- 列 = 从电源轨的最长路径深度，行 = 并联分支各占一行
- 竖线是电源轨，横向导线自动在列间走线，汇合处垂直折线
- 只靠 Pillow 出图，不需要 cairosvg/graphviz；中文字体用 `C:/Windows/Fonts/msyh.ttc`

已知边界：`Or`/`And` 分支盒、复杂汇合（两支合并到同一盒子）只保证可读、不保证与 TIA 完全同构；
DB、变量表这类 XML 没有 FlgNet，解析结果是 0 段（不报错）。

---

### 2.1 lad_lint.py —— 结构自检（自查用这个，不是用图）

`lad_lint.py`，同一个 FlgNet 解析器，输出纯文本问题清单。**编译能过但逻辑不对**
的那类错（常开常闭接反、线圈挂空、并联分支没接回电源轨、置位复位打同一标签）编译器不报，
用图给人看快，但给代理自查要靠它。

```bat
cd <SKILL_DIR>\scripts
python lad_lint.py 块.xml              :: 只报 error/warn，有 error 退出码=1
python lad_lint.py 块.xml --net 5      :: 只看第 5 段
python lad_lint.py 块.xml --all        :: 连 info（置位复位同段等）一起报
python lad_lint.py 块.xml --json
```

检查项（**规则不在这里**：与文本侧 `s7dcl_lint.py` 共用 `lad_rules.py`，码、级别、措辞只有一份）：

| 码 | 级别 | 检查 | 说明 |
|---|---|---|---|
| ELE002 | error | 死路 | 触点/边沿后面没接东西，电流到不了线圈 |
| ELE003 | warn | 线圈无驱动 | 线圈进线没接任何触点/功能块（常通） |
| ELE004 | warn | 触点接常量 | 触点接 `TRUE/FALSE/1/0`，等于被常通/常断 |
| ELE005 | warn | 操作数缺失 | 触点/线圈/边沿没绑定变量 |
| ELE006 | info | 参数全空 | 盒子的参数一个都没填（骨架） |
| SEM001 | warn | 双线圈 | 同一 NETWORK 里同一变量被多个普通线圈写，后者覆盖前者 |
| SEM002 | info | 置位复位同段 | 同一 NETWORK 里同一变量既 S 又 R（正常写法，提醒确认互斥） |
| SEM003 | warn | 普通线圈与 S/R 混用 | 同一段同一变量两种写法都有，谁赢看扫描顺序 |
| GRA001 | error | 未接电源轨 | 元件没有从 `Powerrail` 接进来，梯级不会得电 |
| GRA002 | warn | 孤立元件 | 前后都没接线 |
| GRA003 | error | 梯级断开 | 上游没连到电源轨 |
| GRA004 | warn | 汇合块输入不足 | OR/AND 少于 2 个输入 |
| GRA005 | error | 汇合块无输出 | OR/AND 后面没接东西 |
| GRA006 | warn | 功能块未使能 | `EN` 没接能流 |
| GRA007 | warn | 参数未赋值 | 盒子的输入引脚空着 |

`python lad_lint.py --codes` 打印这张表。

验证记录：`PLC_1_FB_Lamp8Rotate.xml` 干净块 0 error / 0 warn；手工删掉第 3 段
`<Wire UId="41">`（Contact 30 `out` → PBox 31 `in`）后立刻报
`Contact(30)：触点后面没接任何东西（死路）` + `PBox(31)：没有从电源轨接进来`。

---

### 实测样本

实测时用的样本（未随包，按同结构自备即可）：
`PLC_1_Main.xml`（1 段，FB 调用）、`PLC_1_FB_Lamp8Rotate.xml`（38 段 / 323 个元件）。

---

## 三、`task.py` — 任务看板 + 缺漏审计

回答"还欠什么"，不靠临时想起来。

```bash
python scripts/task.py audit           # 任务 + 覆盖维度 + 规则
python ... task.py audit --strict   # 有缺漏退出码 1
python ... task.py board            # 写 交付/tasks/任务看板.md（在工作区 bridge/ 下）
python ... task.py list|add|start|done|block|note
```

- 任务库 `tasks.json`：id/title/area/status/priority/created/updated/source/notes/evidence。
- 覆盖维度 `dimensions.json`：每条可机检（`file` / `dir_has_files` / `file_contains` / `grep`），当前 46 条，全过。
- 规则 R1–R5：设备块无用例 / 回归基线是否全绿 / 交付文档是否比源码旧 / 代码里的 TODO / 技能里写死的路径是否还在。

自动化第一次就抓到的真问题：同一张卡连跑第二遍 TC11 偏差从 0.18 mm 涨到 16.14 mm → 负载模型位置没复位 → 又追到"外部源不重导就不会重新生成"这个坑（见技能 §20）。


---

## 四、`scl_lint.py` 等 — SCL 静态检查 + "四步法"刷新块

### 4.1 `scl_lint.py` — 编译 0 error 不等于程序对

```bash
python scripts/scl_lint.py <文件或目录> [--json]
```

| 检查 | 级别 | 为什么要查 |
|---|---|---|
| 除零 `/ 0`、`MOD 0` | error | 运行时 CPU 直接报错停在那一句 |
| `RUNTIME()` 缺 `MEM :=` | error | TIA 报"参数不匹配"，不查就得多编译一轮 |
| 绝对地址 `%I/%Q/%M/%DB` | error | 块内写绝对地址，换设备/重组硬件就崩 |
| REAL 用 `=` / `<>` 比较 | warn | 浮点精确比较几乎永远不成立 |
| `CASE` 缺 `ELSE` | warn | 没命中时目标变量保留上一次的值 |
| 变量读在写之前 | warn | 静态变量首次扫描读到的是 0 |
| 自赋值 `#x := #x;` | warn | 空操作，通常是写错变量名 |
| **含非 ASCII 却缺 BOM** | warn | TIA 按 GBK 读成乱码、常报莫须有的语法错（规则 14，2026-11-30 新增） |
| 代码区混入非 ASCII | warn | 块名/注释该走 `.s7res`，代码标识符保持 ASCII（规则 12） |
| 保留字作标识符 | error | IEC/TIA 保留字当变量名，编译或导入会炸（规则 13） |
| `REAL_TO_INT/DINT` | info | 是截断不是四舍五入 |
| 声明未使用 / 空分支 / 未被调用的块 | info | 残留声明、`THEN END_IF` 空壳、跨文件扫描（规则 8/10/11） |

（核心规则共 14 条，`--styleguide` 再叠 SG01–SG05 五条命名/结构规范。）

验证：仿真模型 `motion_sim/` 12 个文件 → error 0 / warn 4 / info 3（2026-11-30 实测）；
构造的坏样本 `tests\fixtures\lint_bad.scl` 命中 3 条（保留字 error + 代码区非 ASCII 2 处 warn，exit=1）。

### 4.2 `update_blocks.py` — 一条命令走完四步

```bash
python scripts/update_blocks.py \
  --project D:/.../SimBench.ap21 --device PLC_1 \
  --scl D:/.../motion_sim/src [--expect "bReset := #bReset"] [--show-export] [--dry-run]
  [--hash-store <json>] [--no-hash-check] [--force] [--allow-unchanged]
```

做的事：`删块 → 删源 → 重导源 → 生成 → 编译 → 保存`。参数里 `--expect` 会导出一份 `.s7dcl` 校验代码里真的有那行；
生成按“FB → 实例 DB → OB”排序并带多轮重试（FB 之间有多背景依赖）。前置条件：TIA 界面里没有打开同一个工程（否则报“已被用户打开”）。

**两道哈希闸**（都是给“`GenerateBlocksFromExternalSource` 返回 success 但块没变”这类老坑装的）：

| 闸 | 什么时候 | 判据 | 退出码 |
|---|---|---|---|
| 读侧（T030） | 动手**之前**：读到的块 vs 上次记录 | 有块对不上 = 项目被外部改过（TIA 里手改/别的脚本）→ 拒写，免得“删块+重导”把人家改动冲掉 | 3 |
| 写侧 | 动手**之后**：改前 vs 改后 | 有块内容没变（源没更新/生成没生效） | 2（加 `--allow-unchanged` 放行）|

记录文件默认 `<工程>/../../block_hashes.json`（SimBench 就是 `work/motion_sim/block_hashes.json`），`--hash-store` 可改。
首次接入用 `--no-hash-check` 建记录；确实是自己刚在 TIA 里改的，用 `--force` 越过读侧闸（成功后会把新哈希写回）。失败运行**不**更新记录。

实测（2026-11-17）：首次 `--no-hash-check` 记下 12 个块哈希；把 `FB_ServoSim` 的记录改成 `deadbeefdeadbeef` 后重跑 →
`! FB_ServoSim: deadbeefdeadbeef → 3894a11c8fee7a6a ← 记录之后被改过`、`拒绝继续`、**退出码 3**；加 `--force` → 继续并重新记录 12 个块。

早前的整链实测：12 个块全部刷新 → 编译 0 error → 重新出卡 → 重启实例 → **14/14 用例全过**。


**快速通道（T025，按块指纹跳过）**：每次运行先只读每块的 `FingerprintProvider`（一次 IPC，~0.01 s），
和上次记录的指纹 + 源文件 sha256 比对；**源码和工程都没变的文件整文件跳过**，不再“删块+重导+导出比对”。
`block_hashes.json` 里每块记 `{hash, fp, src}`，`fp` 必须在**编译之后**取——编译会改 `Code`/`ProgramCode`
指纹，编译前记的值下次必然对不上，通道就永远不触发（实测踩过）。

实测（SimBench 12 块）：什么都不改 → `快速通道：12 个文件…整文件跳过`，**36.7 s → 22.7 s**；
只改一块 → `快速通道：11 个文件跳过` + `~ FB_PlantSim: 2df44296d418a5aa → bf45ae14f6b21aed`，退出码 0。

**两道护栏（T023，借官方“窄包装器”实践）**：

| 参数 | 作用 |
|---|---|
| 路径锁（默认开） | 工程不在工作区（默认 `..\..\bridge`，`TIA_BRIDGE_DIR` 可改）内直接拒绝、退出码 1。代理最常见的错不是写错代码，是**改错工程** |
| `--allow-outside` | 明确要动仓库外工程时才加（输出里会标出来） |
| `--max-compile N` | 编译最多 N 次（默认 5），失败不会无限重试烧时间 |

实测：仓库外工程 → `拒绝：工程不在本仓库内`、rc=1；`--max-compile 0` → rc=1；正常工程不受影响（走快速通道 25 s）。

### 4.3 `write_points.py` — 谁写了这个变量

```bash
python scripts/write_points.py <文件或目录> [--var X] [--block Y] [--json]
```

按变量列出**写点行号**和**读点行号**，再挑三类可疑：

| 可疑项 | 含义 |
|---|---|
| 多写点 | 同一个变量在**同一条逻辑路径**上被写两次（不同 CASE/IF 分支各写一次不算） |
| 只读没人写 | 值永远是初值——`rActX` 卡在 99.96 那类 |
| 只写没人读 | 死变量，通常是被漏掉的输出或残留 |

实现要点：①要按 `IF/CASE` 的**分支路径签名**判断是不是"同一条路径"，否则平级两个 IF 各写一次会被误报；
②`RUNTIME(MEM := #x)` 的 `MEM` 是 InOut，算写；③`Pin := #x` 传参算读。
实测：第一次跑就抓到 `FB_ServoSim.rVelPrev` 写了没人读（加速度限幅搬进轨迹后留下的残留），
删掉后走四步法刷新 → 编译 0 error → 出卡 → 重启 → **14/14 仍全过**。

### 4.4 变异测试：用例真的抓得住错误吗

`mutate.py` 属于回归工具链，跑在母项目的运动控制样本工程上（`<工程>\work\motion_sim\tools\`），**不随本包分发**——本包没有可回放的样本工程与用例集。

做法本身值得保留：对源码做一处定点替换 → 四步法刷新 → 出卡 → 重启实例 → 跑用例 → 看**预期用例**是否变红 → 恢复源码 → 恢复基线并复跑。

判据只能是「预期失败 ⊆ 实际失败」——失败会连锁，不能要求"只红一条"。母机上故意改坏三处（加速度上限、编码器分辨率、丢步窗口）都被抓到，源码恢复后基线 14/14。

### 4.5 时间加速：`IInstance.ScaleFactor`

PLCSIM Advanced 支持真时间缩放（实测 `0→100 mm` 这段动作：1× 用 1.56 s、10× 用 0.158 s、100× 用 0.021 s）。
模型取时用 `RUNTIME(MEM := ...)`，所以加速后模型时间自动跟着走。
**但纯时间判据的用例会失真**（10× 下 `TC3`、`TC7` 变红）——功能类开 10× 省时间，时间类必须 1×；跑完记得设回 1.0。

### 4.6 `review_check.py` — 按 A/B/C 三级清单审代码

```bash
python scripts/review_check.py 源文件或目录 [--min-level A|B|C] [--json]
python scripts/review_check.py --list      # 看有哪些检查项
```

把 `references/review.md` 里**能用文本判定**的那部分变成自动检查，每条都带 `文件:行` 和那行代码：

| 级别 | 规则 | 判什么 |
|---|---|---|
| A | A1 急停信号未取反 | 有急停类变量，但一次都没以 `NOT` / `= FALSE` 参与逻辑 |
| A | A2 正/反无硬互锁 | 置位某一方向的路径上，没有另一方向的常闭触点 |
| A | A3 复位附带启动 | 复位条件里带启动信号 |
| A | A4 上电自启动 | 首次扫描/`_STARTUP` 里直接置位输出 |
| A | A5 模式切换未清输出 | 手/自动判断后 6 行内没有清输出/复位 |
| B | B1 通讯无超时 | 用了通讯/心跳标志，但没有 TON/超时判断 |
| B | B2 定时器多处驱动 | 同一 TON 实例被调用两次以上 |
| B | B3 REAL 等值比较 | REAL 用 `=` 比较（赋值 `:=` 不算） |
| B | B4 只有软限位 | 有软限位判断、没有硬限位输入 |
| C | C1 魔术数字 | 同一常量裸写 ≥2 处 |
| C | C2 报警码裸写 | 数字直接写进报警变量 |

有 A 级发现时退出码 1，否则 0。**注释里的词不算**（会先剥 `//` 与 `(* *)`），`bFreeStop`/`bFastStop` 这类"自由停车"也不会被误判成急停。

实测：`motion_sim/` 12 个文件 → A 0 / B 1 / C 2（B 那条是伺服模型按设计只有软限位）；负样本 `tests/fixtures/review_bad.scl` 里 7 种问题全部命中、退出码 1。

**它判不了的**（脚本每次都会打印）：急停是否真走安全回路、输出级有无硬件/接触器互锁、Force 表是否有残留强制。这三条只能进 TIA 看。


### 4.7 写前闸（`--allow-protected`，退出码 4）

动任何块之前先读三个地方：**know-how 保护块**（`block.IsKnowHowProtected`，能导出但**导入不了**）、
**UMAC 受保护工程**（`UmacConfigurator.EngineeringFunctionRights` 非空）、**F 块**
（`block.GetService[SafetySignatureProvider]()` 非空）。任一命中就停下、**退出码 4**：

```bash
python update_blocks.py --project ... --scl ...            # 命中就拒写
python update_blocks.py --project ... --scl ... --allow-protected   # 明知故犯
```

理由：这三类对象被"删块 + 重导"覆盖后，Openness **不会给任何警告**——保护块直接变普通块、F 块的安全签名作废。
`--self-test` 是不连 TIA 的纯逻辑测试，`selftest.py` 用它（保护块必须判 4、加 `--allow-protected` 判 0）。

## 五、`export_report.py` — 工程清单导出（交付时不再手写表）

```bash
python scripts/export_report.py \
  --project D:/.../SimBench.ap21 --device PLC_1 --out <输出目录>
```

一条命令读出工程的**块表、变量表、IO 地址表**，写 `工程清单.md` + `blocks.csv` / `tags.csv` / `io.csv`（CSV 带 BOM，Excel 直接开）。

实测（SimBench）：块 14 个（FB 6 / DB 4 / OB 1 / 遗留 LAD FB 1 等）、变量 25 个、IO 25 个。

踩的坑：
- `Portal.Projects.Open()` **不能吃 `pathlib` 路径**，要 `System.IO.FileInfo(str(p))`；
- 多语言文本（`MultilingualText`）**`str()` 只会给出类型名**，必须遍历 `Items`，条目的成员是 `Language` + `Text`（不是 `Culture`）；
- 取注释时优先中文条目，取不到退回第一条；本工程多数标签本来就没写注释，所以注释列是空的——这是工程现状，不是脚本没读到。

**行数预算 `--budget`（默认 400 行/表，`0` = 不限）**：markdown 里每张表超过预算就**整表省略**，
只留一行 `> 本表 N 行，超过预算 400，**已整表省略**（完整数据见 tags.csv）`。
不截断的理由：被截断的表看上去像全量，比"没有这张表"更危险。CSV 永远全量。

实测 SimBench（14 块 / 25 变量 / 25 IO）：默认预算 → 85 行完整表；`--budget 5` → 21 行、
三张表各留一条省略说明，CSV 仍是 15/26/26 行。


## 六、`selftest.py` — 一条命令把工具全跑一遍

工具散着放，改过任何一个都可能悄悄坏掉（路径、编码、CLSID）。这一条把 **30 项**冒烟全跑，约 1 秒出结果；两种布局都认（工作区 `tools/<子目录>/`、随包平铺 `scripts/`）：

```bash
python scripts/selftest.py          # 全跑
python scripts/selftest.py -v       # 附带每条命令的原始输出
python scripts/selftest.py --only scl   # 只跑名字含 scl 的
```

| 检查 | 判据 |
|---|---|
| docsearch 中文 / 英文 / 读页 | 能命中、能打出整页正文 |
| lad 出图（OR 分支样本） | 退出码 0、PNG 落盘 |
| lad 结构自检（38 段大块） | `error 0` |
| scl 静态检查（设备模型） | `error 0` |
| scl 审查（真代码 / 负样本） | 真代码放行、负样本必须抓到 A1 |
| 任务看板审计 | `缺失 0` |
| 技能触发用例 | `12/12` |

有失败项退出码 1，可直接挂进 `task.py audit` 之前的手工步骤。样本缺失时标注 `skip`，不算失败。

## 七、lad_fold.py — 梯形图折成布尔表达式

出图是给人看的；**给代理、给 diff、给对话看的应该是文本逻辑**。这一条把 FlgNet 折成表达式：

```bash
python lad_fold.py 块.xml              # 全部段
python lad_fold.py 块.xml --net 5      # 只看第 5 段
python lad_fold.py 块.xml --json o.json
```

```
段 5 N02.0 步_正1s 节拍
  [TON][39] <- TRUE   ; PT := T#1s, time_type := Time
  "闸_步_正1s" (S) <- "定时_步_正1s.Q"
  "闸_步_正1s" (R) <- "步_正1s" · ¬"定时_步_正1s.Q"
  [Rl][48] <- "定时_步_正1s.Q" · [P]   ; in := "灯组输出", n := 1, out => "灯组输出"
```

记号：`·` 串联、`+` 并联、`¬` 常闭、`(S)/(R)` 置位复位、`<-` 得电条件、`[P]` 上升沿、`[盒子][UId]` 非布尔元件。
每段末尾给"读/写"清单，认不出的元件用 `?UId` 并在 `⚠ 未展开` 里点名（**静默丢弃是最坏的失败**）。

三条语义约定（都是从 FlgNet 图推的，实测过）：
1. 触电的出 = 进 AND 自己（常闭取反）；`O` 的出 = 各进 OR，`A` = AND。
2. **线圈串联时往下游传的是 RLO（进来的能流）**，不是操作数——所以急停复位那种 `(R)` 链，17 个线圈显示同一个条件。
3. 盒子有 `en` 用 `en` 当能流，没有的（`TON`/`CTU`）用 `in`；`in` 是值还是能流取决于盒子，别混。

---

### 7.1 `lad_to_scl.py` —— 反向生成：梯形图 → SCL 语句（T048）

```bash
python lad_to_scl.py 块.xml                    # 打到屏幕
python lad_to_scl.py 块.xml -o out.scl --check # 落文件并过校验门
python lad_to_scl.py 块.xml --net 5            # 只看第 5 段
```

- **走 AST 不走 FlgNet**：复用 `lad_fold.py` 的能流折叠（触点 AND、`O` 汇合 OR、`A` 串联 AND、取反 NOT），
  再按线圈类型出语句：`Coil` → `x := 条件;`、`SCoil`/`RCoil` → `IF 条件 THEN x := TRUE/FALSE; END_IF;`。
- 条件里的 `[P]`/`[N]`（沿触点）会在结尾提醒"需要 R_TRIG/F_TRIG 实例"；`Move`/`TON`/`Add` 这类盒子与块调用
  只出 `IF 条件 THEN` 骨架 + 参数旁注，并进"未生成元件"清单——**不假装生成对了**。
- 校验门（`--check`）：括号配平、`IF`/`END_IF` 配平、语句以 `;` 结尾；不过就**退出码 6**，不写文件（借 laddoc 的原则）。
- 实测：`Tgp_Boolean_LAD.xml` → `"Active" := ("A" OR "B") AND NOT "Inhibit";`（selftest 的黄金样本）；
  `PLC_1_FB_Lamp8Rotate.xml` 38 段 544 行、未生成元件 91 个（全是盒子）；`PLC_1_Main.xml` 的 FB 调用被如实标为未生成。

## 八、`vci_export.py` —— 工程级的 `git diff`

```bash
python scripts/vci_export.py \
  --project D:/.../SimBench.ap21 --device PLC_1 \
  [--root D:/.../work/motion_sim/vci] [--name SimBench] \
  [--list-formats] [--force-format SimaticML] [--no-commit]
```

干的事：用 TIA 自带的 **VCI（Version Control Interface）** 把一个 PLC 的每个块导成**一个文本文件**，
首次自动 `git init` 并提交，之后每次跑就是一个 commit——`git diff` 直接看到"哪个块改了几行"。

- 格式自动挑：SCL 块导 `.scl`；DB 与 LAD 块导 `.s7dcl`（LAD 另带 `.s7res`）；都不支持时退回 `SimaticML`。`--list-formats` 只打印每块支持哪些格式。
- 只做"导出 + 提交"，**不回写**工程；改程序仍走 `update_blocks.py`。
- workspace 是**存在工程里**的（`<root>/.vci/workspace.vci.config` + 工程对象）：同名的直接复用，没有就新建。

两个 API 坑（都实测）：
1. `ExportObject` 的第二个参数名叫 `relativeWorkspaceDirectoryPath`，**但给相对路径会报**
   `The argument 'relativeWorkspaceDirectoryPath' cannot be a relative path`——必须传**绝对** `DirectoryInfo`。
2. 参数是 `DirectoryInfo` 不是 `Path`；`ws.GetSupportedFileFormats(block)` 返回的是 `IEnumerable`，要先 `list()`。
3. 拿接口用 `project.GetService[VersionControlInterface]()`；`WorkspaceGroup.Name` 在中文 TIA 里是「版本控制接口」。

实测（2026-11-17，SimBench）：15 个块 → 17 个文件（`Main.scl`、12 个 `.scl`、4 个 `.s7dcl` + 1 个 `.s7res`）。
演示：给 `FB_PlantSim` 加一行注释 → `update_blocks.py` 刷新 → 再导 → `git show` 里正好是

```
diff --git a/FB_PlantSim.scl b/FB_PlantSim.scl
@@ -32,4 +32,5 @@ BEGIN
+	  // vci diff 演示：这一行应出现在 git diff 里
 	  #rPos := #rPos + #rVel * #rDt;
```

删掉注释再走一遍，commit 就是 `1 deletion`——来回都干净。

---

**变量表与 UDT（T019）**：只导块是不够的——块里用到的符号名、UDT 定义都在别处，导回来会编译不过。
现在默认一并导出：变量表 → `TagTable_<名>.xml`、UDT → `Type_<名>.xml`（都在 workspace 根目录）。`--no-tags` 可关。

坑（实测）：**`ExportObject` 的目标目录必须在 workspace 根目录下且必须是根本身**——
给 `root/TagTables` 这样的子目录会报 `Error when calling method 'ExportObject' of type '...Workspace'`，
**没有 InnerException**，极难定位。变量表只支持 `SimaticML` 一种格式，别用通用的 `pick_format` 去挑。


**每版本归档 `.zap`（T035）**：硬件组态没有文本形态，VCI 管不到它。加 `--zap` 后，导出完、commit 完，
再把整个工程归档一份：`<工程目录>/../archive/<工程名>_<YYYYmmdd-HHMM>.zap`（默认；`--zap-dir` 可改）。

实测 SimBench：`0.9 MB`、154 个条目、`testzip()` 无损坏、内含 `SimBench.ap21`。

坑：**有未保存改动时 `Archive` 直接失败**（报 `Error when calling method 'Archive'`，没有具体原因），
所以归档前要先 `project.Save()`；另外 `Archive(DirectoryInfo, 名字, 模式)` 写出的**文件名不带扩展名**，
要自己改名成 `.zap`。模式取值 `ProjectArchivationMode`：`None` / `Compressed` / `DiscardRestorableData` /
`DiscardRestorableDataAndCompressed`，我们用 `Compressed`。


### 8.1 全线 SIMATIC SD 文本（`--sd`，T046）

默认按 `SCL > SimaticSD > SimaticML` 挑格式，结果是"SCL 块是文本、LAD 块是 XML"。加 `--sd` 就**全都要 SD**：

```bash
python vci_export.py --project ... --root work/motion_sim/vci_repo --sd
```

- 每一块都导成 `.s7dcl`（LAD 是 `RUNG wire#powerrail / Contact( "X" ) / S_Coil( #Y ) / END_RUNG` 这种**人能读**的文本），
  多语言文本（块标题/网络标题/注释）落在同名 `.s7res`。
- **有一块不支持 SD 就失败、退出码 5** —— 宁可报错，也不要悄悄退回 XML 让仓库变成半文本半 XML。
- 实测 SimBench：14/14 块全部 SD（含唯一的 LAD 块 `FB_SortByHeight`），仓库 19 个文件里 14 个 `.s7dcl` + 1 个 `.s7res`。
- 导出前会先删同名旧文件（西门子 simatic-sd 技能里记的坑：目标文件已存在时 `ExportAsDocuments` 会抛异常）。

## 九、`ip_snapshot.py` —— 动网卡之前先存一份

```bash
python scripts/ip_snapshot.py save [--tag 备注]
python scripts/ip_snapshot.py show
python scripts/ip_snapshot.py restore [--dry-run] [--only "以太网"]
python scripts/ip_snapshot.py list
```

快照存 `work/net/ip_<时间>_<tag>.json` 并同步 `latest.json`；`restore` 按快照生成 `netsh` 命令
（静态 IP 走 `set address ... source=static`，DHCP 走 `source=dhcp`），执行后自己复检，仍有差异就返回 1。

- 取值走 `ip_dump.ps1`（PowerShell，`[Console]::OutputEncoding = UTF8`），拿 name/index/status/dhcp/地址/网关/DNS。
- 网卡名含空格照样能设：`netsh ... name="以太网 2"` 实测可用。
- 为什么需要它：跑 PLCSIM 会把虚拟网卡拉进 `192.168.0.x`，用完不复原，实体网卡就再也连不上 PLC。

## 十、两个小工具：扫新增文件 / 修 TIA 帮助服务

```bash
python scripts/scan_new.py --since 2026-11-16 --roots "C:/" "D:/" [--top 40] [--json out.json]
powershell -ExecutionPolicy Bypass -File scripts/fix_help_service.ps1
```

- `scripts/scan_new.py`：全盘扫"指定日期之后新增/变化"的文件，按目录聚合 + 每天汇总 + 最大文件榜；跳回收站、System Volume、Defender、WinSxS 等。全盘约 17 s。
  就是它把 6.4 GB 的 TIA 崩溃转储和 1.7 GB 的更新包挖出来的。
- `scripts/help_service_check.ps1`（只读看状态：StartType/Stopped/监听端口）、`scripts/help_service_inspect.ps1`（只读看 exe、账户、依赖、
  帮助根目录与同批被禁用的西门子服务）——排查前先跑这两个，别直接改。
- `scripts/fix_help_service.ps1`：TIA 里按 F1 报 `(0028:0000031) 帮助在浏览器中无法打开` 时用——把 `Siemens TIA Help Viewer Service` 从 Disabled 改成 Manual 并启动，正常会监听 `127.0.0.1:5112`。
  回滚：`sc.exe config "Siemens TIA Help Viewer Service" start= disabled`。**ps1 必须存成 UTF-8 with BOM**，否则 PS5.1 按 GBK 读会报 `Unexpected token`。

---

## 十一、`bc.py` —— 面包屑，定位 Openness 到底崩在哪

Openness 走 .NET Remoting over named pipe：TIA 服务端硬崩时**客户端不会立刻收到异常**，IPC 静默、客户端卡住，只有**下一次**调用才抛 `CommunicationObjectFaultedException`。
→ **报错的那次调用，几乎从来不是崩在半路的那个。**

```bash
python bc.py --site       # 崩溃点 = 最后一条没有 RETURNED 的 BEFORE
python bc.py --tail 30    # 看最后 30 行
python bc.py --demo       # 造演示日志并解析（自检用）
```

用法（在 Openness 脚本里）：

```python
import sys; sys.path.insert(0, "scripts")
from bc import Breadcrumb
bc = Breadcrumb()                        # 默认 work/openness_bc.log，每次运行清空
with bc.step("Projects.Open"):
    project = tia.Projects.Open(FileInfo(path))
with bc.step(f"export {name}", obj=block):
    ws.ExportObject(...)
```

三条铁律：**追加写**（绝不覆盖，否则崩溃现场被"崩溃后写的日志"盖掉）、**运行开头清空**、**每个可疑调用前后各一条**。

配对是按**操作名**而不是顺序出栈——崩溃之后客户端还会写出若干"崩溃后"的 RETURNED（那是下一次调用的），按顺序出栈会把真凶洗白。

已接入 `update_blocks.py`（`new TiaPortal` / `Projects.Open` / `Compile` 三个关键步骤）。

### 11.1 看门狗（无人值守必开）

Openness 调用是同步 .NET Remoting，**卡住时无法从外部取消**——TIA 弹了模态框（比如"项目已被别的实例打开"
"是否允许此程序连接"），调用就一直挂着，脚本永远不返回。

所以 `update_blocks.py` / `vci_export.py` 默认带看门狗：单次调用超过 `--timeout`（默认 300 s）
就写一条日志并**硬退出，退出码 9**：

```
[20:07:06.906] !! WATCHDOG Projects.Open 超过 300s 未返回，判定卡死（多半是 TIA 弹了模态框），强制退出
```

`--no-timeout` 只在交互式调试时用。看门狗线程独立于被卡住的主线程，所以它还活着。

实测：`bc.py --watchdog-demo 1`（模拟一个永不返回的调用）→ 1 s 后退出码 **9**，`selftest` 第 14 项就测这个。

> 结论：无人值守时**只能**用 `TiaPortal(WithoutUserInterface)` 自建实例（我们的工具都这么做），
> 不要去 attach 用户正在用的 TIA 窗口——那才是弹框和抢焦点的主要来源。

## 十二、`rebuild.py` —— 一份 spec，一条命令重建工程（T033）

真正可再生的资产是 `src/*.scl` + VCI 文本树 + `.zap` 归档，工程文件夹只是产物。
这个脚本把"复制工程 → 删块 → 删源 → 重导 → 多轮生成 → 编译 → 保存"固化成一个命令。

```bash
python rebuild.py --spec work/motion_sim/project.spec.json
# 可选：--out work/_rebuild/try1  --keep  --no-compile  --max-compile 5  --timeout 300
```

spec 放在源码旁边，里面的路径**相对 spec 文件**：

```json
{
  "name": "SimBench",
  "template": "tia/SimBench",
  "device": { "name": "PLC_1", "mlfb": "6ES7214-AH50-0XB0", "version": "V4.1" },
  "sources": ["src"],
  "tagTables": [], "types": [], "compile": true
}
```

- `template`：工程文件夹（含 `.ap21`）。G2 不能让"从零建 + 硬件编译"跑通（见 `references/tooling.md`），
  所以只能从已能出卡的工程复制；spec 省掉 template 会直接报错而不是硬试。
- `sources`：目录或单文件，取 `*.scl`；同名文件只导一次。
- `tagTables` / `types`：可选，导 `TagTable_*.xml` / `Type_*.xml`（VCI 导出的那套）。
- 产物：`<out>/<工程名>/`（可用的工程）+ `<out>/build.json`（每块哈希、编译结果、rc）。

**实测（SimBench，12 个源）**：`已导入外部源 12/12` → `编译 error=0` → `工程已保存`，
耗时约 1 分半；`build.json` 里 12 个块哈希与原工程 `block_hashes.json` **逐个相同（12/12 一致）**——
这才是"文本能完整重建工程"的硬证据，比"编译通过"更强。

## 十三、`verify_roundtrip.py` —— 证明"只剩文本也能重建工程"（T036）

自动化要敢用"文本是真相"的前提，就得能证明这句话。这个工具把工程**复制一份**，在副本上
删掉所有块和外部源，只从 `*.scl` 重新导入、多轮生成、编译，通过后把副本删掉——原工程一个字节都不动。

```bash
python verify_roundtrip.py --project <工程目录>\<工程名>.ap21 \
    --device PLC_1 --scl motion_sim/ [--keep] [--max-compile 5]
```

- 复用 `update_blocks.py` 的 `path_lock` / `delete_block` / `delete_source` / `find_source` / `compile_plc`
  和 `ORDER_DELETE` / `ORDER_GEN` 顺序，不另写一套删装逻辑。
- `--keep` 保留副本（默认删），`--max-compile` 同 `update_blocks.py`。
- 判据只有一条：**在副本上重建完还 compile error=0**。这与 `rebuild.py` 的"12 个块哈希逐个相同"互补——
  一个测"能重建"，一个测"重建出来一模一样"。

**实测（SimBench，12 个源）**：`已导入外部源：12/12` → `编译：Warning error=0` →
`结论：文本源可以完整重建这个工程并编译通过（0 error）`，30.7 s，副本自动删除。

## 十四、`hardware_snapshot.py` —— 硬件组态也要能 diff（T043）

**先记一条硬事实**：TIA V21 的 Openness API **没有** `ExportHardware` / `ImportHardware`。
把 `PublicAPI\V21\net48` 下所有程序集的 `.xml` 方法表搜了一遍，零命中（`Device` 只有
`ShowInEditor/Delete/GetAttribute(s)/PlugCopy/PlugMove/PlugNew…`），社区里的 AML 往返要么基于更早版本、
要么走 UI。所以这里退一步：**读设备树 + 读节点属性，落成文本快照**。

```bash
python hardware_snapshot.py --project <工程目录>\<工程名>.ap21 [--git] [--deep]
```

- 产物在 `<工程目录>/hw/`：`hardware.md`（人看：路径/槽位/型号/订货号/固件）+ `hardware.json`（机读）。
- 槽位用 `PositionNumber`、型号用 `TypeName`、订货号 `OrderNumber`、固件 `FirmwareVersion`；
  换模块、挪槽位、插/拔子系统，快照都会变，`git diff` 一眼可见。
- `--deep` 把每个节点的全部属性也写进 json（排查用，diff 会吵）。

**实测（SimBench）**：设备 1 个、节点 26 个；CPU 识别为 `CPU 1214C DC/DC/DC` / `6ES7 214-1AH50-0XB0` / `V4.1`。

**取不到的**：PN 设备名和 IP 地址。V21 里 `GetService[Node]()` 在 pythonnet 下抛
`TypeError: No match found for given type params`，`DeviceItem.Addresses` 给的是 IO 地址
（`StartAddress/Length/IoType`）不是网络地址。**IP 的变更记录只能靠 `.zap` 归档**（`vci_export.py --zap`）。
## 十五、软件单元（software unit）下的块与外部源（T039，已支持）

`update_blocks.py` / `rebuild.py` / `verify_roundtrip.py` 不再只认 **PLC 根**：块和外部源先找根，
根里没有就逐个软件单元找（`PlcUnitBase.BlockGroup` / `PlcUnitBase.ExternalSourceGroup`），
导入时用 `--unit` 决定落在哪里。

```text
plc.GetService[PlcUnitProvider]().UnitGroup.Units      # PlcUnitComposition：Create(name) / Find(name) / Count
单元.BlockGroup / 单元.ExternalSourceGroup / 单元.TagTableGroup / 单元.TypeGroup
```

```bash
python update_blocks.py --project X.ap21 --device PLC_1 --scl <工作区>\src                 # 不写 --unit：和以前一样只认根
python update_blocks.py --project X.ap21 --device PLC_1 --unit UnitA --scl <工作区>\src    # 指定单元
python update_blocks.py --project X.ap21 --device PLC_1 --unit auto --scl <工作区>\src     # 同名源已在哪个单元就地更新
```

- `rebuild.py` 的 spec 可写 `"unit": "UnitA"` 或 `"unit": "auto"`；`verify_roundtrip.py` 同样有 `--unit`。
- `--undo` 把快照里的块导回**原来的组**（单元里的块不会被塞回 PLC 根）。
- **软件单元只支持 S7-1500**（官方帮助 `ProgUnitsenUS` 全篇标题带 "(S7-1500)"）；S7-1200 G2 这类 CPU
  上 `plc.GetService[PlcUnitProvider]()` 返回 None，此时行为与以前完全一致（只看根）。
- 自测：`python update_blocks.py --self-test` 新增一项，用假 `PlcUnitProvider`（假 `GetService.__getitem__`）
  验证「根 + 单元」的查找与放置；真机验证要等 1500 工程。

## 十六、导入前闸 / 编译诊断归并 / 自有语料检索（2026-11-30 新增）

补的是老缺口：LAD 侧以前只有 `lad_lint.py`，而它吃的是**导入之后**导出的 FlgNet XML——写坏了得先进 TIA 才知道。

### 16.1 `s7dcl_lint.py` —— 导入前的第一道闸

```bash
python scripts/s7dcl_lint.py 块.s7dcl          # 有 error 退出码 1；读不了文件 2
python scripts/s7dcl_lint.py 目录/ --json       # 批量 + 机器可读（--quiet-info 只留 warn 以上）
python scripts/s7dcl_lint.py --selftest        # 11 项变异自检，改了解析器先跑它
```

电气/语义那 9 个码（ELE002–006、SEM001–003、ELE001）**与 FlgNet 侧的 `lad_lint.py` 共用
`lad_rules.py`**——同一份程序过两个工具，码、级别、措辞一模一样，两份报告可以直接合并去重。
`--codes` 分两段打印：本文件专属的编码/导入/结构/风格码，和共用的电气/语义码。

本文件专属码（编码 EXC/IMP/SYN/STR/STY/SCL）。查 **27 个码**（`--codes` 就是全表）：编码 ENC001–003；导入杀手 IMP001–008（梯级行尾分号、
LAD 里出现 BEGIN、P_Contact、缺 BlockTitle、块号重复、OB 带块号、缺 `.s7res`、pragma 未紧邻 NETWORK）；
结构 SYN001 + STR010–012（悬空出口/分支未定义/引用在前）；电气 ELE001–006；语义 SEM001–003
（SEM002 现在是**真按 NETWORK 判**，跨段置位/复位不再误报）；风格 STY000/001；SCL001 只提示跳过。

191 个真实导出件里它揪出 4 个尾部双 `END_FUNCTION_BLOCK`（导入必失败），其余 187 个零 error。

### 16.2 `compile_diag.py` —— 把编译报错归并成根因

```bash
python scripts/compile_diag.py --json out.json   # TIA 编译结果 JSON
python scripts/compile_diag.py --text 报错.txt   # 或直接粘文本 / stdin
```

`norm_msg` 抹掉对象名与 5 位以上编号后归并，附 6 类根因对策；每轮写进 `work/ledger.csv` 轮次账本。
一句话用法：**同一根因只修一次，别逐条改错**。

### 16.3 `build_self_index.py` + `search_self.py` —— 自己写过的块与经验

```bash
python scripts/build_self_index.py              # 建库 → work/tia_self.db
python scripts/search_self.py 扇出 --limit 3     # --kind s7dcl|scl|md|all、--read N、--json
```

按块切片（LAD 块整段、md 按标题切）；过不了 `s7dcl_lint` 的块**不入库**；同名迭代版本折叠，只留最新 6 个。
改完代码或补充经验后重跑一次建库。

### 16.4 `lad_rules.py` —— LAD 检查规则的唯一实现（2026-11-30）

两个入口，一份规则：

| 入口 | 输入 | 阶段 |
|---|---|---|
| `s7dcl_lint.py` | `.s7dcl` 文本 | 导入前 |
| `lad_lint.py` | 导出的 FlgNet XML | 导入/导出后 |

`lad_rules.py` 只认归一化的 `El`（net / kind / operand / has_in / has_out / reaches_rail …），
两个解析器各自把自己读成 `El`，检查（`check_common` 电气语义 + `check_graph` 图结构）只写一遍。
以前两边各写一套，7 项重叠且口径相反（双线圈一个按 NETWORK、一个按整文件），同一段程序
过两个工具会得到**相反结论**——这比不查更糟。现在语义检查一律按 NETWORK 判。

### 16.5 `verify_gate.py export-check` —— 给 `export_verify` 阶段找生产者

以前 `check-deliverable` 默认要求四个阶段，其中 `export_verify` **全仓没有任何工具去记录**，
所以永远是 MISSING、永远不许交付。现在有了生产者：

```bash
python scripts/verify_gate.py export-check 导出目录/     # 完事自动 record export_verify
python scripts/verify_gate.py stage-table               # 四个阶段分别谁来产证
python scripts/verify_gate.py check-deliverable --require lint export_verify
```

`export-check` 查四件事：`.s7dcl`/`.s7res` 必须带 UTF-8 BOM、`.scl` 含中文必须带 BOM、
双 BOM 直接判死、每个 `.s7dcl` 过一遍导入前闸（`s7dcl_lint` 有 error 就整批不通过），
外加"每个 `.s7dcl` 有没有同名 `.s7res`"（缺了是 warn，不是 error）。

## 附：工具清单（按文件）

所有脚本都平铺在 `scripts/` 下（旧布局是 `tools/<子目录>/`，已合并；下文小节标题保留分组叫法）。
路径都不写死：`TIA_BRIDGE_DIR` 指工作区、`TIA_SKILL_DIR` 指外部 TIA-Skill 树、`TIA_PORTAL_DIR` 指 TIA 安装目录、
`TIA_DOC_DB_DIR` 指帮助索引目录（`tia_help*.db` 所在，默认 `bridge/work/docsearch`）、`TIA_HELP_ROOT` 指帮助语料
（默认 TIA 安装目录下的 `Help`），没设就按包同级 / 常见安装位置自动探测。

| 分组 | 文件 | 干什么 |
|---|---|---|
| `docsearch/` | `build_index.py` · `search.py` · `build_self_index.py` · `search_self.py` | 帮助全文索引/检索 · 自有语料（块+经验）索引/检索 |
| `lad/` | `lad_render.py` · `lad_lint.py` · `lad_rules.py`（共用规则） · `lad_fold.py` · `lad_to_scl.py` · `s7dcl_lint.py` | 梯形图出图 / 结构自检（导入后）/ **导入前文本检查** / 折成布尔表达式 / 转 SCL |
| `scl/` | `scl_lint.py` · `write_points.py` · `update_blocks.py` · `review_check.py` · `rebuild.py` · `compile_diag.py` | 静态检查 / 写点分析 / 四步法刷新(两道哈希闸) / A-B-C 级审查 / **编译诊断归并** |
| `net/` | `ip_snapshot.py` · `ip_dump.ps1` | 网卡快照与还原（两个文件都平铺在 `scripts/`）|
| `tasks/` | `task.py` · `tasks.json` · `dimensions.json` | 任务看板 + 缺漏审计 |
| `docs/` | `export_report.py` | 工程清单（块表/变量表/IO 表 → md + csv）|
| `git/` | `vci_export.py` · `verify_roundtrip.py` · `hardware_snapshot.py` | VCI 导出每块一文件 + git 提交 / 往返验证 / 硬件快照 |
| `inspect/` | `scan_new.py` | 扫新增文件 |
| `tia/` | `fix_help_service.ps1` · `help_service_check.ps1` · `help_service_inspect.ps1` | 修 TIA 帮助服务（平铺在 `scripts/`）|
| `openness/` | `bc.py` | 面包屑日志，定位 Openness 崩溃调用 |
| `—` | `selftest.py` | 30 项工具自检（两种布局都能跑：工作区 `tools/<子目录>/` 与随包 `scripts/`；缺 docsearch 索引等样本时自动跳过）|
| `—` | `tia_paths.py` | 定位 Openness `PublicAPI\Vxx\net48`：`TIA_PORTAL_DIR` → `%ProgramFiles%` → C–H 盘 → V21 兜底 |
| `—` | `package_check.py` | 投稿前合规自检（绝对路径、frontmatter、版本一致性…）|

