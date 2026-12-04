# Golden-case 回归框架

把"反复调试才对的 PLC 架构约束"固化成确定性断言，纯文本、秒级、不依赖博途。
每次改动技能文档 / LAD 蓝图 / 生成逻辑后跑一遍，立刻知道金标准有没有被破坏。

## 跑法

```bash
python tests/run_golden.py              # 全部用例
python tests/run_golden.py dual_axis    # 单个用例
python tests/run_golden.py --list       # 列出用例
python tests/run_golden.py --selftest   # 判定器自检（防假阳性/假阴性）
```

退出码：0 = 全通过，1 = 有失败，2 = 用例不存在。可直接接 CI。

## 目录

技能商店只接受「根目录 / 二级目录 / 文件」两级结构，所以本目录是平的，不设子文件夹：

- `dual_axis.json`、`lad_blueprints.json`：用例定义，每条断言含 `id`、`why`（为什么锁这条）、`type`、匹配参数。
- `dual_axis_main.s7dcl`：金标准源码副本（博途编译 0 错后导出的真实源码）。
- `run_golden.py`：判定器。

## 断言类型

| type | 含义 |
|---|---|
| `count_min` | 模式出现次数 ≥ value |
| `count_exact` | 一组模式各自精确等于给定次数 |
| `all_present` | 一组模式全部出现 |
| `absent` | 模式不得出现 |
| `step_sequence` | `in2` 步骤值覆盖 first..last 连续区间 |
| `bom` | 文件带 UTF-8 BOM |
| `file_contains` | 另一份文件的文本含一组模式锚点（边界限技能包根目录） |

## 现有用例

- `dual_axis_handling`：双轴搬运 LAD 主控。锁定用户铁律——两个独立轴库、速度是变量、
  两轴共用绝对定位位（同时到达）、上电 FirstScan 回原 + 双轴完成握手、启动按钮 I0.6、
  11 步目标、5 秒定时 FB 调用、抓料阀 5 置 6 复、Inc 换步 + 复位定位位、步骤 12 归零循环、
  全 LAD（无 SCL 式 `);`）、UTF-8 BOM。共 14 条断言。
- `lad_blueprints`：校验 `references/lad-blueprints.md` 仍含金标准关键结构锚点，防止蓝图文档
  与实测源码脱节。用 `file_contains` 断言，不依赖 s7dcl 夹具。

## 新增用例

1. 把博途编译通过后的真实源码复制进本目录（同级）。
2. 在本目录建 JSON，`fixture` 写同级文件名，`assertions` 写要锁的约束，每条写清 `why`。
3. 先跑 `--selftest` 确认判定器正常，再跑新用例，最后做一次篡改验证（改坏夹具确认会 FAIL）。

## 分层实测路线（参考官方 openness-testing）

本框架目前是**第 1 层：文本/架构断言**——纯文本、秒级、不连博途。官方 `siemens/tia-portal-ai-extensions`
的 `openness-testing` 技能是连真实 TIA 的 live 集成测试架构。可按层扩展：

| 层 | 内容 | 依赖 | 何时跑 |
|---|---|---|---|
| 1 文本断言 | 本 golden 框架（架构约束/BOM/步序） | 无，纯文本 | 每次改动 + CI 必跑 |
| 2 编译检查 | Openness `CompileSoftware` 0 错 0 警 | 本机 TIA | 交付前 |
| 3 在线读值 | 接 `references/sim-bench.md` 设备模型测试台 | 本机 PLCSIM | 回归/验收 |

原则：**第 1 层永远可跑、进任意 CI**；第 2/3 层需用户自行启动 TIA / PLCSIM（仿真启动权归用户，
本包不擅自起仿真）。第 3 层可参考社区 `S7UnitTest`（S7 单元测试 + CI 集成）。CI 串接见 `references/ci-git-workflow.md`。
