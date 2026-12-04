#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""selftest.py — 一条命令把所有本地自建工具跑一遍，确认它们都还能用。

为什么需要：这些工具散在 tools/ 下七个目录里，改过任何一个都可能悄悄坏掉
（改路径、改编码、改 CLSID 都可能）。每次改完跑来一遍，比"记得测一下"可靠。

用法：
  python tools/selftest.py            # 全跑
  python tools/selftest.py -v         # 把每条命令的原始输出也打出来
  python tools/selftest.py --only lad # 只跑名字里带 lad 的

退出码：有失败项时 1。
原则：只读。唯一会写盘的是 lad_render 的示例图（写到 work/selftest/ 下）。
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable

# 2026-11-30：本脚本有两种落地布局，必须都能跑——
#   工作区布局：<bridge>/tools/selftest.py      工具在 tools/<子目录>/x.py，样本在 work/ 与 ../fixtures/
#   随包布局  ：<skill>/scripts/selftest.py      工具平铺成 scripts/x.py，样本在 <skill>/tests/fixtures/
# 以前只认工作区布局，导致技能包里跑出来 13 项"退出码 2"。
_LAYOUT_HAS_TOOLS = (ROOT / "tools").is_dir()


def _tool(rel: str) -> str:
    """把 tools/<子目录>/x.py 换成实际存在的那个；两种布局都能跑。"""
    if (ROOT / rel).is_file():
        return str(ROOT / rel)
    if rel.startswith("tools/"):
        flat = ROOT / "scripts" / Path(rel).name
        if flat.is_file():
            return str(flat)
    return rel


# 技能触发用例的脚本：优先本包内的技能包（自包含），找不到才退回历史 ~/.dsh 副本。
# 两个都没有时该用例按 needs 缺样本跳过，不会 FAIL。
_DSH_SKILL = Path.home() / ".dsh" / "skills" / "tia-plc"
_WS_SKILL = ROOT / ".dsh" / "skills" / "tia-plc"          # 本工作区的技能安装副本
_V5_SKILL = ROOT.parent / "v5" / "tia-portal-assistant"    # 现行基线的技能镜像
_SKILL_CANDS = [ROOT, _WS_SKILL, _V5_SKILL,
                ROOT.parent / "tia-portal-assistant", _DSH_SKILL]
SKILL = next((d for d in _SKILL_CANDS if (d / "evals" / "run_evals.py").is_file()), _DSH_SKILL)
EVALS = SKILL / "evals" / "run_evals.py"

# 样本文件（缺了就跳过并标注，不算失败）
# 2026-11-25：技能包把样本统一收到 tests/fixtures/，工具侧按同一位置兜底，
# 免得"清样本"清成永久 SKIP——同一份样本两边都能用。
_SKILL_FIXTURE_DIRS = [ROOT / "tests" / "fixtures",
                       ROOT / ".dsh" / "skills" / "tia-plc" / "tests" / "fixtures",
                       ROOT.parent / "v5" / "tia-portal-assistant" / "tests" / "fixtures",
                       ROOT.parent / "tia-portal-assistant" / "tests" / "fixtures",
                       _DSH_SKILL / "tests" / "fixtures"]


def _fixture(*cands: Path) -> Path:
    for c in cands:
        if c.is_file():
            return c
    return cands[0]


def _skill_fixture(name: str) -> Path:
    for d in _SKILL_FIXTURE_DIRS:
        if (d / name).is_file():
            return d / name
    return _SKILL_FIXTURE_DIRS[0] / name


FIXTURE_LAD = _fixture(ROOT.parent / "fixtures" / "typed-graphical" / "native" / "Tgp_Boolean_LAD.xml",
                       _skill_fixture("Tgp_Boolean_LAD.xml"))
BIG_BLOCK = _fixture(ROOT.parent / "plc-assistant" / "工作" / "_vci_test" / "ws" / "PLC_1_FB_Lamp8Rotate.xml",
                     ROOT.parent / "tia-portal-assistant" / "plc-assistant" / "工作" / "_vci_test" / "ws" / "PLC_1_FB_Lamp8Rotate.xml",
                     _skill_fixture("PLC_1_FB_Lamp8Rotate.xml"))
SRC_DIR = ROOT / "work" / "motion_sim" / "src"
if not SRC_DIR.is_dir():
    # 包内不带仿真台时，拿随包模型源码当样本（两种布局都试）
    for _c in (ROOT / "motion_sim", ROOT.parent / "tia-portal-assistant" / "motion_sim"):
        if _c.is_dir():
            SRC_DIR = _c
            break
BAD_SCL = _fixture(ROOT / "work" / "review_bad.scl", _skill_fixture("review_bad.scl"))
def _db(name: str) -> Path:
    """索引可能在 <bridge>/work/docsearch，也可能在 <TIA_SKILL>/v5-data/docsearch。

    两种布局的 ROOT 不同（工作区是 bridge、随包是技能目录），所以按目录向上找，
    命中 `*-data/docsearch` 与 `work/docsearch` 即用，别硬编码某一层。
    """
    seen = []
    for base in [ROOT, *ROOT.parents][:5]:
        seen.append(base / "work" / "docsearch")
        seen.append(base / "docsearch")
        seen.extend(sorted(base.glob("*-data/docsearch")))
    for d in seen:
        if (d / name).is_file():
            return d / name
    return ROOT / "work" / "docsearch" / name


DB_ZH = _db("tia_help.db")
DB_EN = _db("tia_help_en.db")
# 可再生件（约 700 MB）在总包里默认不随附，缺了就跳过，见 README「已知取舍」
ALLOW_MISSING = "doc.index.zh,doc.index.en,tools.vci.repo"
# 随包布局不往包内写东西（否则每跑一次自检，包里就多两张示例图）
OUT = ROOT / "work" / "selftest" if _LAYOUT_HAS_TOOLS else Path(tempfile.gettempdir()) / "tia_selftest"


class Case:
    def __init__(self, name, args, cwd, expect_exit, expect_text=None, absent_text=None, needs=None, note=""):
        self.name = name
        self.args = args
        self.cwd = cwd
        self.expect_exit = expect_exit        # None = 不检查
        self.expect_text = expect_text        # 必须出现的子串（可多个）
        self.absent_text = absent_text
        self.needs = needs                    # 需要的文件，缺失则 skip
        self.note = note


def run(case: Case, verbose: bool) -> tuple[str, str]:
    if case.needs and not case.needs.exists():
        return "SKIP", f"缺少样本 {case.needs}"
    # 不写 .pyc：自检会在包内反复 spawn 子进程，每跑一次就多一坨 __pycache__（可再生的垃圾）
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
    t0 = time.time()
    argv = list(case.args)
    if argv:
        argv[0] = _tool(argv[0])
    try:
        p = subprocess.run([PY] + argv, cwd=str(case.cwd), capture_output=True,
                           text=True, encoding="utf-8", errors="replace", env=env,
                           timeout=300)
    except subprocess.TimeoutExpired:
        # 工具卡死（正是 bc 看门狗要防的场景）不该炸掉整轮自检
        return "FAIL", "超时 300 s（工具卡住，多半是 TIA 侧弹了模态框或 IPC 无响应）"
    out = (p.stdout or "") + (p.stderr or "")
    dt = time.time() - t0
    if verbose:
        print(f"      $ {' '.join(case.args[:3])} …\n{out.strip()[:800]}")

    if case.expect_exit is not None and p.returncode != case.expect_exit:
        return "FAIL", f"退出码 {p.returncode}（应为 {case.expect_exit}）  {dt:.1f}s"
    for t in ([case.expect_text] if isinstance(case.expect_text, str) else (case.expect_text or [])):
        if t and t not in out:
            return "FAIL", f"输出里没有「{t}」  {dt:.1f}s"
    if case.absent_text and case.absent_text in out:
        return "FAIL", f"输出里不该出现「{case.absent_text}」  {dt:.1f}s"
    return "PASS", f"{dt:.1f}s"


def _audit_args() -> list[str]:
    """缺索引/历史的包里，把那几个可再生维度声明为可跳过，其余照常严格。"""
    args = ["tools/tasks/task.py", "audit", "--strict"]
    if not (DB_ZH.exists() and DB_EN.exists() and (ROOT / "work" / "motion_sim" / "vci" / ".git").exists()):
        args += ["--allow-missing", ALLOW_MISSING]
    return args


def build_cases() -> list[Case]:
    return [
        Case("docsearch 中文检索", ["tools/docsearch/search.py", "TON 定时器", "--limit", "3"],
             ROOT, 0, "命中", needs=DB_ZH, note="索引存在时必须命中；索引未重建则跳过"),
        Case("docsearch 英文检索", ["tools/docsearch/search.py", "PLC data types UDT", "--lang", "en", "--limit", "3"],
             ROOT, 0, "命中", needs=DB_EN, note="英文库"),
        Case("docsearch 读页", ["tools/docsearch/search.py", "PROFINET 设备名 分配", "--limit", "1", "--read", "1"],
             ROOT, 0, "分配", needs=DB_ZH, note="--read 打整页正文，不报命中数"),
        Case("lad 出图（OR 分支样本）", ["tools/lad/lad_render.py", str(FIXTURE_LAD), "-o", str(OUT)],
             ROOT, 0, None, needs=FIXTURE_LAD),
        Case("lad 折成布尔表达式（OR 分支）",
             ["tools/lad/lad_fold.py", str(FIXTURE_LAD)], ROOT, 0,
             '("A" + "B") · NOT "Inhibit"', needs=FIXTURE_LAD,
             note="折叠语义的黄金样本（取反用 NOT，不用 ¬：GBK 控制台编不出 ¬）"),
        Case("lad → SCL 反向生成（OR 分支）",
             ["tools/lad/lad_to_scl.py", str(FIXTURE_LAD), "--check"], ROOT, 0,
             '"Active" := ("A" OR "B") AND NOT "Inhibit";', needs=FIXTURE_LAD,
             note="反向生成的黄金样本"),
        Case("lad 折成布尔表达式（38 段大块）",
             ["tools/lad/lad_fold.py", str(BIG_BLOCK), "-q"], ROOT, 0, "38 段", needs=BIG_BLOCK),
        Case("lad 结构自检（38 段大块应 0 error）",
             ["tools/lad/lad_lint.py", str(BIG_BLOCK), "--all"],
             ROOT, 0, "error 0", needs=BIG_BLOCK),
        Case("LAD 码表（图侧，规则来自 lad_rules）",
             ["tools/lad/lad_lint.py", "--codes"], ROOT, 0, "GRA001",
             note="两个入口同一套码"),
        Case("LAD 码表（文本侧，与图侧同源）",
             ["tools/lad/s7dcl_lint.py", "--codes"], ROOT, 0, "SEM002",
             note="规则改动只需改 lad_rules.py"),
        Case("验证门阶段表（export_verify 有生产者）",
             ["tools/tasks/verify_gate.py", "stage-table"], ROOT, 0, "export-check",
             note="以前这阶段没人产证、永远 MISSING"),
        Case("写前闸判定（保护块必须拒写）",
             ["tools/scl/update_blocks.py", "--self-test"],
             ROOT, 0, "preflight 干净=0 保护块=4 放行=0", note="不连 TIA 的纯逻辑测试"),
        Case("scl 静态检查（设备模型应 0 error）", ["tools/scl/scl_lint.py", str(SRC_DIR)],
             ROOT, 0, "error 0", needs=SRC_DIR),
        Case("scl 审查（真代码应放行）", ["tools/scl/review_check.py", str(SRC_DIR)],
             ROOT, 0, None, needs=SRC_DIR),
        Case("scl 审查（负样本必须被抓）", ["tools/scl/review_check.py", str(BAD_SCL)],
             ROOT, 1, "A1 急停信号未取反", needs=BAD_SCL, note="负样本抓不到就是脚本失效"),
        Case("核对清单快照（scan 源目录）",
             ["tools/git/manifest.py", "scan", str(SRC_DIR), "--out", str(OUT / "mf.json")],
             ROOT, 0, "已写", needs=SRC_DIR, note="给目录做 sha256 快照"),
        Case("核对清单对比（自身对自身应无差异）",
             ["tools/git/manifest.py", "diff", str(OUT / "mf.json"), str(OUT / "mf.json")],
             ROOT, 0, "无差异", note="diff 有差异必须退出 1"),
        Case("变更指纹对比（diff 语义）",
             ["tools/git/changeset.py", "--self-test"],
             ROOT, 0, "自检通过", note="不连 TIA，只验 diff 的增删改/校验和判定"),
        Case("XSD 校验器可用",
             ["tools/git/xsd_check.py", "--help"],
             ROOT, 0, "SimaticML", note="官方 Schemas 目录自动发现；找不到也只是退出 2"),
        Case("面包屑崩溃点定位", ["tools/openness/bc.py", "--demo"],
             ROOT, 0, "BEFORE export FB_B on PlcBlock 'FB_B'",
             note="演示日志里 FB_B 之后只有 FB_C 的 RETURNED，必须判 FB_B 是崩溃点"),
        Case("看门狗（卡住的调用应硬退出 9）",
             ["tools/openness/bc.py", "--watchdog-demo", "1"],
             ROOT, 9, "WATCHDOG",
             note="Openness 调用卡死时宁可退出也不挂着；退出码 9 是约定值"),
        Case("对象树遍历（嵌套组/坏节点/限深）",
             ["tools/openness/objtree.py", "--self-test"], ROOT, 0, "嵌套组/坏节点/限深",
             note="不连 TIA：坏节点必须被记下且不中断"),
        Case("读结果缓存（key/命中/清空）",
             ["tools/openness/cache.py", "--self-test"], ROOT, 0, "缓存自检",
             note="不碰真缓存，在临时目录里演一遍"),
        Case("崩溃诊断判定（四种现场）",
             ["tools/openness/diag.py", "--demo"], ROOT, 0, "4/4 通过",
             note="卡死/服务端崩/管道断/无证据 必须分开判"),
        Case("任务看板审计", _audit_args(), ROOT, 0, "缺失 0"),
        Case("技能触发用例", [str(EVALS)], ROOT, 0, "12/12", needs=EVALS),
        Case("v4 防幻觉门禁（改动即作废）", ["tools/tasks/verify_gate.py", "--self-test"],
             ROOT, 0, "verify_gate 改动即作废机制 -> OK", note="SemaPLC 式硬门禁"),
        Case("v4 格式锁 tia.json（BOM 与格式校验）", ["tools/git/tia_manifest.py", "--self-test"],
             ROOT, 0, "tia_manifest BOM 与格式锁校验 -> OK", note="项目级导出格式锁"),
        Case("v4 VCI 导出按 tia.json 定格式（清单优先 / 漂移可判失败）",
             ["tools/git/vci_export.py", "--self-test"],
             ROOT, 0, "vci_export tia.json 格式锁 -> OK",
             note="不碰 TIA：清单查找、格式挑法、块分类都要能离线验"),
        Case("v4 SCL 官方风格检查（Styleguide V2.1.0）", ["tools/scl/scl_lint.py", str(SRC_DIR), "--styleguide"],
             ROOT, 0, "error 0", needs=SRC_DIR, note="官方 Styleguide 可选档位"),
    ]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--only", default=None, help="只跑名字里含该词的项目")
    a = ap.parse_args()

    cases = build_cases()
    if a.only:
        cases = [c for c in cases if a.only in c.name]
    OUT.mkdir(parents=True, exist_ok=True)

    print(f"本地工具自检：{len(cases)} 项\n" + "-" * 64)
    fail = 0
    skip = 0
    for c in cases:
        st, detail = run(c, a.verbose)
        if st == "FAIL":
            fail += 1
        elif st == "SKIP":
            skip += 1
        mark = {"PASS": "ok  ", "FAIL": "FAIL", "SKIP": "skip"}[st]
        print(f"[{mark}] {c.name:<40} {detail}")

    print("-" * 64)
    passed = len(cases) - fail - skip
    # 原来写 len(cases)-fail：SKIP 被算成通过，"27 / 27 通过"掺了水（2026-11-30 修）
    print(f"{passed} / {len(cases)} 通过"
          + (f"，{skip} 项跳过（缺样本）" if skip else "")
          + (f"，{fail} 项失败" if fail else ""))
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
