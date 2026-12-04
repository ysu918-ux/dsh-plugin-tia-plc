#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""review_check.py — 按 references/review.md 的 A/B/C 三级清单，对 SCL 源码做"能机检的那部分"审查。

用法：
  python review_check.py 文件或目录 [更多...] [--json] [--min-level A|B|C] [--quiet]
  python review_check.py --list            # 列出全部检查项与它判什么

设计原则：
  * 只报"文本可判定"的东西，每条都带 文件:行 + 那行代码；判不了的明确写进"待人工"。
  * 不猜业务意图：命中=有证据，未命中≠没问题（脚本最后会重申这点）。
退出码：有 A 级发现时 1，否则 0。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

LEVELS = ("A", "B", "C")
LEVEL_CN = {"A": "会伤人/烧设备", "B": "工艺会错", "C": "可维护性"}

# ---------------------------------------------------------------- 变量类别

# 急停类：这类信号接成常开（不取反）就是致命错
RE_ESTOP = re.compile(r"(急停|紧停|EStop|E_Stop|EMG|EMERGENCY|SafetyStop|安全停止)", re.I)
RE_NOT_ESTOP = re.compile(r"(Free|Fast|Soft|Slow|Quick)Stop", re.I)


def estop_tokens(line: str) -> list[str]:
    """从一行里取出急停类变量名；bFreeStop / bFastStop 这类“自由停车”不算。"""
    out = []
    for m in re.finditer(r"[#\w]+", line):
        t = m.group(0)
        if RE_ESTOP.search(t) and not RE_NOT_ESTOP.search(t):
            out.append(t)
    return out
# 复位类
RE_RESET = re.compile(r"(复位|Reset|Clear|清输出|清标志|(?<![A-Za-z])Rst\b)", re.I)
# 启动类
RE_START = re.compile(r"(启动|起动|Start|Run_Cmd|RunCmd|自动运行)", re.I)
# 正/反转对
PAIRS = [("正转", "反转"), ("正行", "反行"), ("Fwd", "Rev"), ("Forward", "Reverse"),
         ("CW", "CCW"), ("Up", "Down"), ("上升", "下降")]
# 模式
RE_MODE = re.compile(r"(自动|手动|Auto|Manual|Mode|模式)", re.I)
# 限位
RE_SOFT_LIMIT = re.compile(r"(软限位|SoftLimit|Soft_Limit|rSoftM)", re.I)
RE_HARD_LIMIT = re.compile(r"(硬限位|HardLimit|Hard_Limit|限位开关|LimitSw|bLimit)", re.I)
# 通讯/看门狗
RE_COMM = re.compile(r"(通讯|通信|Comm|Heartbeat|心跳|Watchdog|看门狗)", re.I)
# 输出类（置位/线圈）
RE_OUT_SET = re.compile(r"(#\w*(?:Q|Out|输出|Valve|Motor|Lamp|Buzzer)\w*)\s*:=\s*(?:TRUE|1)\b", re.I)
RE_COIL_S = re.compile(r"^\s*(?:SCoil|\(S\))\s*$", re.I)
# 定时器实例调用
RE_TON_CALL = re.compile(r"\"?(\w+)\"?\s*\(\s*IN\s*:=", re.I)
# 裸数字（排除 0/1 这种布尔常用值）
RE_NUMBER = re.compile(r"(?<![\w.#])(\d{2,}(?:\.\d+)?)(?![\w.])")

# ---------------------------------------------------------------- 工具

def iter_files(paths: list[str]) -> list[Path]:
    out: list[Path] = []
    for p in paths:
        q = Path(p)
        if q.is_dir():
            out += sorted(q.glob("*.scl"))
        elif q.is_file():
            out.append(q)
    return out


def read(p: Path) -> str:
    return p.read_text(encoding="utf-8-sig", errors="replace")


def body_range(lines: list[str]) -> tuple[int, int]:
    """返回 BEGIN 之后第一行到 END_* 的行号区间（1-based, 半开）。"""
    start = 1
    end = len(lines)
    for i, ln in enumerate(lines, 1):
        if re.match(r"^\s*BEGIN\b", ln):
            start = i
            break
    for i in range(len(lines) - 1, -1, -1):
        if re.match(r"^\s*END_(FUNCTION_BLOCK|FUNCTION|ORGANIZATION_BLOCK|DATA_BLOCK)\b", lines[i]):
            end = i + 1
            break
    return start, end


def find_lines(lines, start, end, pred):
    for i in range(start - 1, min(end, len(lines))):
        if pred(lines[i]):
            yield i + 1, lines[i].rstrip()


# ---------------------------------------------------------------- 检查

def strip_comments(text: str) -> str:
    """去掉 // 行注释与 (* *) 块注释；只用于分析，行号不变（逐行留空）。"""
    out, in_block = [], False
    for ln in text.splitlines():
        buf, i = [], 0
        while i < len(ln):
            if in_block:
                j = ln.find("*)", i)
                if j < 0:
                    i = len(ln)
                    break
                in_block, i = False, j + 2
                buf.append(" ")
            elif ln.startswith("(*", i):
                in_block, i = True, i + 2
            elif ln.startswith("//", i):
                break
            else:
                buf.append(ln[i])
                i += 1
        out.append("".join(buf))
    return "\n".join(out)


def check_file(p: Path) -> list[dict]:
    s = read(p)
    code_s = strip_comments(s)          # 只看代码，注释里的词不算
    code_lines = code_s.splitlines()
    lines = s.splitlines()
    b0, b1 = body_range(lines)
    found: list[dict] = []

    def add(level, rule, msg, ln=None, code=None, hint=""):
        found.append({"level": level, "rule": rule, "msg": msg,
                      "file": str(p), "line": ln, "code": (code or "").strip(), "hint": hint})

    # A1 急停接成常开（没有一次取反就登不了）
    estop_hits = []
    for i in range(b0 - 1, min(b1, len(code_lines))):
        toks = estop_tokens(code_lines[i])
        if toks:
            estop_hits.append((i + 1, code_lines[i].rstrip(), toks))
    if estop_hits:
        neg = [h for h in estop_hits
               if re.search(r"NOT\s+\S*(?:EMG|EStop|E_Stop|急停)", h[1], re.I)
               or re.search(r"(?:EMG|EStop|E_Stop|急停)\w*\s*=\s*FALSE", h[1], re.I)]
        if not neg:
            ln, code, toks = estop_hits[0]
            add("A", "A1 急停信号未取反",
                f"代码里有急停类信号 {toks[0]}，但一次也没以“常闭/取反”形式参与逻辑；"
                "急停接成常开等于没有急停", ln, code,
                "确认急停在现场是 NC 触点，逻辑里必须用 NOT 或 = FALSE 串在输出之前")

    # A2 正/反互锁
    seen_a2: set[tuple] = set()
    lowered = code_s.lower()
    for a, b in PAIRS:
        if a.lower() in lowered and b.lower() in lowered:
            # 设 A 的地方必须有 B 的常闭
            for name, other in ((a, b), (b, a)):
                sets = list(find_lines(code_lines, b0, b1, lambda l, n=name:
                                       re.search(re.escape(n), l, re.I) and
                                       re.search(r":=\s*(?:TRUE|1)\b|\(\s*S\s*\)", l, re.I)))
                for ln, code in sets:
                    key = (ln, name, other)
                    if key in seen_a2:
                        continue
                    window = "\n".join(code_lines[max(0, ln - 8):ln])
                    guarded = (re.search(r"NOT\s+\S*" + re.escape(other), window, re.I)
                               or re.search(re.escape(other) + r"\w*\s*=\s*FALSE", window, re.I))
                    if not guarded:
                        seen_a2.add(key)
                        add("A", "A2 正/反无硬互锁",
                            f"置位「{name}」的路径上没看到「{other}」的常闭触点",
                            ln, code, "两个方向必须在输出级硬互锁，不能只靠上位机/顺序保证")
                        break

    # A3 复位附带启动
    for ln, code in find_lines(code_lines, b0, b1, lambda l: RE_RESET.search(l) and "IF" in l.upper()):
        window = "\n".join(code_lines[ln - 1:ln + 4])
        if RE_START.search(window) and re.search(r":=\s*(?:TRUE|1)|\(\s*S\s*\)", window):
            add("A", "A3 复位附带启动", "复位条件里带着启动信号，复位后可能直接起车", ln, code,
                "复位只清状态，启动必须另有独立的启动指令")

    # A4 上电自启动
    if re.search(r"(FirstScan|_STARTUP|OB100|OB101|上电首次|初次扫描)", code_s, re.I):
        for ln, code in find_lines(code_lines, b0, b1,
                                   lambda l: re.search(r"(FirstScan|_STARTUP|上电首次)", l, re.I)):
            if re.search(r":=\s*(?:TRUE|1)|\s*\(\s*S\s*\)",
                         "\n".join(code_lines[ln - 1:ln + 4])):
                add("A", "A4 上电自启动", "首次扫描里直接置位输出/启动标志", ln, code,
                    "上电只做初始化与自检，不许直接进入运行")

    # A5 模式切换没清输出
    if RE_MODE.search(s):
        for ln, code in find_lines(code_lines, b0, b1, lambda l: RE_MODE.search(l) and re.search(r"IF\b", l, re.I)):
            tail = "\n".join(code_lines[ln - 1:ln + 6])
            if not re.search(r"(复位|Reset|:= FALSE|:= 0\b)", tail, re.I):
                add("A", "A5 模式切换未清输出", "模式判断后面 6 行内没看到清输出/复位", ln, code,
                    "手/自动切换时必须把另一模式的输出清掉，否则会带着上次状态继续动作")
                break

    # B4 有软限位没硬限位（设备模型/仿真块属于设计如此，故放 B 级）
    if RE_SOFT_LIMIT.search(s) and not RE_HARD_LIMIT.search(s):
        ln, code = next(iter(find_lines(code_lines, b0, b1, lambda l: RE_SOFT_LIMIT.search(l))), (None, ""))
        add("B", "B4 只有软限位", "只看到软限位判断，没有硬限位输入参与", ln, code,
            "软限位是程序算出来的，不能替代现场硬限位开关")

    # A7 有通讯没看门狗
    if RE_COMM.search(s) and not re.search(r"(TON|TOF|超时|Timeout)", s, re.I):
        ln, code = next(iter(find_lines(code_lines, b0, b1, lambda l: RE_COMM.search(l))), (None, ""))
        add("B", "B1 通讯无超时判定", "用了通讯/心跳标志，但没有任何超时或看门狗逻辑", ln, code,
            "通讯中断必须能停到安全状态")

    # B2 同一个定时器实例被多处驱动
    ton_calls: dict[str, list[int]] = {}
    for ln, code in find_lines(code_lines, b0, b1, lambda l: RE_TON_CALL.search(l)):
        inst = RE_TON_CALL.search(code).group(1)
        ton_calls.setdefault(inst, []).append(ln)
    for inst, lns in ton_calls.items():
        if len(lns) > 1:
            add("B", "B2 定时器多处驱动",
                f"实例 {inst} 在 {len(lns)} 处被调用（行 {lns}），后一次会覆盖前一次的计时",
                lns[1], "", "一个定时器实例只在一个网络里驱动")

    # B3 REAL 用 = 比较（与 scl_lint 的同类规则，这里只做提醒）
    for ln, code in find_lines(code_lines, b0, b1, lambda l: re.search(r"REAL|Real|LReal", l)):
        if re.search(r"(?<![<>=:!])=(?!=)", code.replace(":=", "  ")):
            add("B", "B3 REAL 等值比较", "REAL/LReal 用 = 比较，几乎永远不成立", ln, code,
                "用容差：ABS(a-b) < eps")

    # C1 魔术数字
    nums: dict[str, list[int]] = {}
    for ln, code in find_lines(code_lines, b0, b1, lambda l: True):
        if code.lstrip().startswith("//"):
            continue
        for m in RE_NUMBER.finditer(code):
            v = m.group(1)
            if v in ("0", "1") or v.startswith("16#"):
                continue
            nums.setdefault(v, []).append(ln)
    for v, lns in sorted(nums.items(), key=lambda kv: -len(kv[1]))[:5]:
        if len(lns) >= 2:
            add("C", "C1 魔术数字", f"常量 {v} 在 {len(lns)} 处裸写（行 {lns[:6]}）", lns[0], "",
                "提成带名字的常量或参数，否则改工艺参数要全文搜")

    # C2 报警码裸写
    codes = [h for h in find_lines(code_lines, b0, b1,
                                   lambda l: re.search(r"(iAlarm|Alarm|Err|错误码)\w*\s*:=\s*\d+", l, re.I))]
    if codes:
        ln, code = codes[0]
        add("C", "C2 报警码裸写", f"共 {len(codes)} 处直接把数字写进报警变量", ln, code,
            "报警码应有对照表（常量或注释），否则现场只能猜")

    return found


# ---------------------------------------------------------------- 输出

def print_report(results: dict[Path, list[dict]], min_level: str) -> None:
    keep = LEVELS[LEVELS.index(min_level):]
    rows = []
    for f, items in results.items():
        for it in items:
            if it["level"] in keep:
                rows.append(it)

    if not rows:
        print("没有发现可机检的问题（注意：这不等于没问题，见末尾）")
        return

    for lvl in keep:
        group = [r for r in rows if r["level"] == lvl]
        if not group:
            continue
        print(f"\n=== {lvl} 级：{LEVEL_CN[lvl]}（{len(group)}） ===")
        for it in group:
            loc = f"{Path(it['file']).name}:{it['line']}" if it["line"] else Path(it["file"]).name
            print(f"  [{it['rule']}] {loc}")
            print(f"      {it['msg']}")
            if it["code"]:
                print(f"      | {it['code'][:110]}")
            if it["hint"]:
                print(f"      → {it['hint']}")

    print("\n说明：以上只是文本能判定的部分。判不了的必须在 TIA 里看："
          "\n  · 急停是否真的走安全回路（不是普通 IO）"
          "\n  · 输出级是否有硬件联锁/接触器互锁"
          "\n  · Force 表是否有残留强制")
    print("  见 references/review.md 的 A/B/C 清单与“已知盲区”一节。")


def main() -> int:
    ap = argparse.ArgumentParser(description="按 A/B/C 三级清单审查 SCL 源码")
    ap.add_argument("paths", nargs="*", help="文件或目录")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--min-level", default="A", choices=LEVELS, help="只报这个级别及以上（默认 A=全报）")
    ap.add_argument("--list", action="store_true", help="列出全部检查项")
    a = ap.parse_args()

    if a.list:
        print("A1 急停信号未取反 / A2 正反无硬互锁 / A3 复位附带启动 / A4 上电自启动 /")
        print("A5 模式切换未清输出 / B1 通讯无超时 / B2 定时器多处驱动 / B4 只有软限位 /")
        print("B3 REAL 等值比较 / C1 魔术数字 / C2 报警码裸写")
        return 0

    files = iter_files(a.paths)
    if not files:
        print("没找到 .scl 文件", file=sys.stderr)
        return 2

    results: dict[Path, list[dict]] = {}
    for f in files:
        try:
            results[f] = check_file(f)
        except Exception as e:  # 不因单个文件崩掉整轮
            results[f] = [{"level": "C", "rule": "解析失败", "msg": str(e),
                           "file": str(f), "line": None, "code": "", "hint": ""}]

    if a.json:
        flat = [it for items in results.values() for it in items]
        print(json.dumps(flat, ensure_ascii=False, indent=2))
    else:
        # 过滤 D 盘长路径，只显示文件名，便于对照
        print_report(results, a.min_level)

    flat = [it for items in results.values() for it in items]
    print(f"\n扫描 {len(files)} 个文件："
          f"A 级 {sum(1 for x in flat if x['level']=='A')} / "
          f"B 级 {sum(1 for x in flat if x['level']=='B')} / "
          f"C 级 {sum(1 for x in flat if x['level']=='C')}")
    return 1 if any(x["level"] == "A" for x in flat) else 0


if __name__ == "__main__":
    sys.exit(main())
