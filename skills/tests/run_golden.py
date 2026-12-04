"""Golden-case 回归判定器：纯文本、秒级、不依赖博途。

把反复调试才对的 PLC 架构约束（两轴独立库、速度变量、同时到达、11 步、
5 秒定时、抓放料次数、LAD 形态、UTF-8 BOM 等）固化成确定性断言。
每次改技能文档 / 蓝图 / 生成逻辑后跑一遍，立刻知道金标准有没有被破坏。

用法：
    python tests/run_golden.py                # 跑全部用例
    python tests/run_golden.py dual_axis      # 只跑某用例
    python tests/run_golden.py --list         # 列出用例
    python tests/run_golden.py --selftest     # 判定器自检（防假阳性/假阴性）

设计原则（防假阳性/假阴性，见交付闸门 D9）：
- 每条断言必须实际读取夹具文本并对模式做匹配，不做"文件存在即通过"。
- --selftest 用已知通过文本和已知失败文本各跑一遍，验证判定器真的能分辨。
- 夹具缺失、用例字段不全、模式非法一律判失败，不静默跳过。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CASES_DIR = HERE                    # 用例就在 tests/ 下（技能商店仅支持两级目录）


def load_fixture(case: dict) -> tuple[str, bytes]:
    rel = case["fixture"]
    path = (HERE / rel).resolve()
    # 防目录穿越
    if HERE not in path.parents and path != HERE:
        raise ValueError(f"夹具路径越界：{rel}")
    raw = path.read_bytes()
    text = raw.decode("utf-8-sig")
    return text, raw


def check(assertion: dict, text: str, raw: bytes) -> tuple[bool, str]:
    typ = assertion["type"]
    if typ == "count_min":
        n = len(re.findall(assertion["pattern"], text, re.M))
        return n >= assertion["value"], f"出现 {n} 次，要求 ≥ {assertion['value']}"
    if typ == "count_exact":
        parts = []
        ok = True
        for c in assertion["checks"]:
            n = len(re.findall(c["pattern"], text, re.M))
            parts.append(f"{n}/{c['value']}")
            if n != c["value"]:
                ok = False
        return ok, "次数 " + " ".join(parts) + "（要求精确匹配）"
    if typ == "all_present":
        miss = [p for p in assertion["patterns"] if not re.search(p, text, re.M)]
        return not miss, "全部存在" if not miss else f"缺少 {len(miss)} 项：{miss}"
    if typ == "absent":
        m = re.search(assertion["pattern"], text, re.M)
        return m is None, "未出现" if m is None else f"不应出现却匹配到：{m.group(0)[:40]}"
    if typ == "step_sequence":
        # 从 EQ_Contact 的 in2 取步骤值，检查连续区间覆盖
        vals = sorted({int(v) for v in re.findall(r"in2\s*:=\s*(\d+)", text)})
        want = list(range(assertion["first"], assertion["last"] + 1))
        miss = [x for x in want if x not in vals]
        return not miss, f"覆盖 {assertion['first']}..{assertion['last']}" if not miss else f"缺步骤 {miss}"
    if typ == "bom":
        has = raw.startswith(b"\xef\xbb\xbf")
        return has, "UTF-8 BOM 存在" if has else "缺少 UTF-8 BOM"
    if typ == "file_contains":
        # 校验另一份文件（如蓝图库）是否含指定锚点，防止蓝图与金标准脱节
        # 边界设为技能包根目录（HERE 的上两级），允许 ../ 回到根再进 references/
        pkg_root = HERE.parent
        target = (HERE / assertion["file"]).resolve()
        if pkg_root not in target.parents and target != pkg_root:
            return False, f"目标文件越界：{assertion['file']}"
        if not target.exists():
            return False, f"目标文件不存在：{assertion['file']}"
        ttext = target.read_text(encoding="utf-8-sig")
        miss = [p for p in assertion["patterns"] if not re.search(p, ttext, re.M)]
        return not miss, "全部存在" if not miss else f"缺少 {len(miss)} 项：{miss}"
    return False, f"未知断言类型：{typ}"


def run_case(case: dict) -> tuple[bool, list[tuple[str, bool, str]]]:
    # 只有需要夹具的断言才读取夹具（file_contains 类不依赖夹具）
    need_fixture = any(a["type"] != "file_contains" for a in case["assertions"])
    if need_fixture:
        text, raw = load_fixture(case)
    else:
        text, raw = "", b""
    results = []
    for a in case["assertions"]:
        ok, detail = check(a, text, raw)
        results.append((a["id"], ok, detail))
    return all(ok for _, ok, _ in results), results


def selftest() -> int:
    """用已知输入验证判定器本身能分辨通过/失败。"""
    good_text = '''{
        S7_PreferredLanguage := "LAD";
    }
    ORGANIZATION_BLOCK "Main"
        "X轴"( 移动速度 := "X轴移动速度", 绝对定位 := "绝对定位" )
        "Y轴"( 移动速度 := "Y轴移动速度", 绝对定位 := "绝对定位" )
        S_Coil( "抓料阀" )
        R_Coil( "抓料阀" )
        Inc( "步骤" )
        R_Coil( "绝对定位" )
    END_ORGANIZATION_BLOCK
    '''
    good_raw = b"\xef\xbb\xbf" + good_text.encode("utf-8")
    bad_text = good_text.replace('"Y轴"(', '"X轴"(')  # 去掉独立 Y 轴库
    bad_raw = good_text.encode("utf-8")  # 去掉 BOM

    probes = [
        ("count_min 通过", {"type": "count_min", "pattern": "\"X轴\"\\s*\\(", "value": 1}, good_text, good_raw, True),
        ("count_min 失败", {"type": "count_min", "pattern": "\"Z轴\"\\s*\\(", "value": 1}, good_text, good_raw, False),
        ("count_exact 通过", {"type": "count_exact", "checks": [{"pattern": "S_Coil\\(\\s*\"抓料阀\"\\s*\\)", "value": 1}]}, good_text, good_raw, True),
        ("count_exact 失败", {"type": "count_exact", "checks": [{"pattern": "S_Coil\\(\\s*\"抓料阀\"\\s*\\)", "value": 5}]}, good_text, good_raw, False),
        ("absent 通过", {"type": "absent", "pattern": "GOTO"}, good_text, good_raw, True),
        ("absent 失败", {"type": "absent", "pattern": "Inc\\("}, good_text, good_raw, False),
        ("bom 通过", {"type": "bom"}, good_text, good_raw, True),
        ("bom 失败", {"type": "bom"}, good_text, bad_raw, False),
        ("step_sequence 失败", {"type": "step_sequence", "first": 1, "last": 11}, good_text, good_raw, False),
    ]
    fail = 0
    for name, a, t, r, expect in probes:
        got, _ = check(a, t, r)
        mark = "OK" if got == expect else "FAIL"
        if got != expect:
            fail += 1
        print(f"  [{mark}] {name}: 期望 {expect}, 得到 {got}")
    print(f"自检：{len(probes) - fail}/{len(probes)} 通过")
    return 0 if fail == 0 else 1


def main() -> int:
    args = sys.argv[1:]
    if "--selftest" in args:
        return selftest()
    cases = sorted(CASES_DIR.glob("*.json"))
    if "--list" in args:
        for p in cases:
            c = json.loads(p.read_text(encoding="utf-8-sig"))
            print(f"  {c['id']:<24} {c['name']}")
        return 0
    if args:
        cases = [p for p in cases if p.stem == args[0] or json.loads(p.read_text(encoding="utf-8-sig"))["id"] == args[0]]
        if not cases:
            print(f"未找到用例：{args[0]}")
            return 2

    total_fail = 0
    for p in cases:
        case = json.loads(p.read_text(encoding="utf-8-sig"))
        print(f"\n=== {case['id']} :: {case['name']} ===")
        try:
            ok, results = run_case(case)
        except Exception as e:
            print(f"  [ERROR] 无法运行用例：{e}")
            total_fail += 1
            continue
        for aid, aok, detail in results:
            print(f"  [{'PASS' if aok else 'FAIL'}] {aid}: {detail}")
        print(f"  -> {'全部通过' if ok else '存在失败'}")
        if not ok:
            total_fail += 1
    print(f"\n总结果：{len(cases) - total_fail}/{len(cases)} 用例通过")
    return 0 if total_fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
