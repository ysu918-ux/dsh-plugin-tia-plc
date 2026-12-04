#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
lad_lint.py — 对 TIA LAD 块 XML 做结构自检（编译器不报、但图上一眼能看出的那类错）。

为什么不用渲染图自查：图片是给人看的。代理看 PNG 只能凭像素猜，逐段核对会漏；
真正能自查的是把 FlgNet 当成图走一遍，用文字把"哪一段、哪个元件、哪条腿断了"点出来。

检查规则本身**不在这里**：与 .s7dcl 文本侧的 `s7dcl_lint.py` 共用 `lad_rules.py`，
本文件只负责把 FlgNet 解析成统一的 `El` 再交给规则（码 ELE/SEM/GRA 见 `--codes`）。

用法:
    python lad_lint.py 块.xml                 # 只报 error/warn
    python lad_lint.py 块.xml --all           # 连 info 一起报
    python lad_lint.py 块.xml --json
    python lad_lint.py 块.xml --net 5         # 只看第 5 段
    python lad_lint.py --codes                # 打印检查码表

退出码：0 = 没有 error；1 = 有 error。
"""
import argparse
import json
import sys

from lad_render import parse_block, build_graph
from lad_rules import El, check_common, check_graph, codes_text

# FlgNet 元件名 → 归一化大类（与 s7dcl_lint 侧同一套口径）
KIND = {
    "Contact": "contact",
    "Coil": "coil",
    "SCoil": "latch",
    "RCoil": "reset",
    "PBox": "edge",
    "O": "join",
    "A": "join",
    "Call": "call",
}


def to_els(idx, net, parts, reach):
    els = []
    for p in parts.values():
        kind = KIND.get(p.kind, "box")
        pins = {k: ("" if v is None else str(v)) for k, v in p.params.items()}
        els.append(El(
            net=idx, where=str(p.uid), kind=kind, name=(p.call or p.kind),
            operand=p.params.get("operand"),
            args=["%s := %s" % (k, v) for k, v in p.params.items()],
            pins=pins, sections=dict(p.sections),
            has_in=bool(p.srcs), has_out=bool(p.dsts),
            reaches_rail=(p.uid in reach),
            n_in=len([s for s in p.srcs if s is not None]),
        ))
    return els


def lint_network(idx, net):
    parts = net["parts"]
    if not parts:
        return []
    roots, _order = build_graph(net)
    reach = set()
    stack = [r.uid for r in roots]
    while stack:
        u = stack.pop()
        if u in reach:
            continue
        reach.add(u)
        for t in parts[u].dsts:
            stack.append(t.uid)
    els = to_els(idx, net, parts, reach)
    return check_common(els) + check_graph(els)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("xml", nargs="?")
    ap.add_argument("--net", type=int, default=None)
    ap.add_argument("--all", action="store_true", help="连 info 一起输出")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--codes", action="store_true", help="打印检查码表后退出")
    a = ap.parse_args()

    if a.codes:
        print(codes_text())
        return 0
    if not a.xml:
        ap.error("缺少块 XML 路径")

    name, nets = parse_block(a.xml)
    all_issues = []
    for i, net in enumerate(nets, 1):
        if a.net and i != a.net:
            continue
        for it in lint_network(i, net):
            it.msg = "%s" % it.msg
            all_issues.append((net.get("title") or "", it))

    if not a.all:
        all_issues = [x for x in all_issues if x[1].level != "info"]

    errs = sum(1 for _t, x in all_issues if x.level == "error")
    warns = sum(1 for _t, x in all_issues if x.level == "warn")

    if a.json:
        print(json.dumps(dict(block=name, error=errs, warn=warns,
                              issues=[dict(title=t, **x.as_dict()) for t, x in all_issues]),
                         ensure_ascii=False, indent=2))
    else:
        print("块 %s：%d 段，error %d / warn %d" % (name, len(nets), errs, warns))
        for title, x in all_issues:
            print("  [%s] 段 %d %s %s%s" % (x.level, x.net, x.code,
                                            (title[:18] + " " if title else ""), x.msg))
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
