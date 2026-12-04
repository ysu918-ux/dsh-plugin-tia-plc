#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""lad_fold.py — 把梯形图（SimaticML FlgNet）折成可读的布尔表达式。

为什么要有它：`lad_render.py` 出的是图，给人看；代理读图只能凭像素猜。
真正适合代理（和代码审查、git diff、贴进对话）的是**文本逻辑**：

    段 5 N02.0 步_正1s 节拍
      "闸_步_正1s" (S) <- "步_正1s" · "定时_步_正1s.Q"
      "RI"[5] <- "定时_步_正1s.Q" · [P]"沿_步_正1s"     ; in := "灯组输出"

约定的记号：
    ·   串联（AND）        +   并联（OR）        ¬   常闭/NOT
    (S) 置位   (R) 复位    <-  线圈得电条件      [P] 上升沿
    [盒子名][UId]  非布尔元件（TON/Move/Add…）只按能流参与，参数原样列出

刻意不做的事：不假装能解释所有盒子。认不出的元件会以 `?UId` 出现并在
末尾"未展开"里点名——**静默丢弃才是最坏的失败**。

用法：
    python tools/lad/lad_fold.py 块.xml                 # 全部段
    python tools/lad/lad_fold.py 块.xml --net 5         # 只看第 5 段
    python tools/lad/lad_fold.py 块.xml --json out.json # 附带结构化结果
"""
from __future__ import annotations

import argparse
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

NS_HINT = "FlgNet"

# 线圈类元件
COILS = {"Coil": "", "SCoil": "(S)", "RCoil": "(R)"}
# 汇合块
JUNCTIONS = {"O": "+", "A": "·"}
# 纯"通过"的元件（按能流直通，但保留记号）
PASS_HINT = {"PBox": "[P]", "NBox": "[N]"}
# 比较框在 LAD 里就是触点：能流 = 进 AND (a op b)
CMP_SYM = {"Ge": ">=", "Le": "<=", "Gt": ">", "Lt": "<", "Eq": "=", "Ne": "<>"}
# 需要单独成句的盒子（非布尔，但会产生动作）
BOX_NAMES = {"Call", "TON", "TOF", "TP", "TONR", "Move", "MOVE", "Add", "Sub", "Mul",
             "Div", "Ge", "Le", "Gt", "Lt", "Eq", "Ne", "Rl", "Rr", "Rs", "Sr",
             "CTU", "CTD", "CTUD", "Mux", "Demux", "Sel", "Limit"}


def lname(tag: str) -> str:
    """{ns}SW.Blocks.CompileUnit → CompileUnit"""
    t = tag.split("}")[-1]
    return t.split(".")[-1]


# --------------------------------------------------------------------------- #
# 解析：只建"逻辑图"，不管坐标
# --------------------------------------------------------------------------- #
class Node:
    __slots__ = ("uid", "kind", "neg", "tvals", "call", "instance", "iscope",
                 "params", "src", "names")

    def __init__(self, uid, kind):
        self.uid = uid
        self.kind = kind
        self.neg = set()        # 取反的引脚
        self.tvals = []         # TemplateValue (名, 值)
        self.call = None
        self.instance = None   # 实例名（定时器/计数器/自定义 FB 的 DB 或多重实例）
        self.iscope = None     # 实例作用域：LocalVariable / GlobalVariable
        self.params = {}        # 引脚 → 值标签（IdentCon 绑定的参数）
        self.src = {}           # 引脚 → [Node]
        self.names = {}         # 引脚 → 标签（operand 这种）


def parse(path: Path):
    """→ (块名, [network{title, nodes, rail_sinks}])"""
    root = ET.parse(str(path)).getroot()
    block = ""
    for el in root.iter():
        if lname(el.tag) == "AttributeList":
            n = el.find("./{*}Name")
            if n is not None and n.text:
                block = n.text.strip()
                break
    nets = []
    for cu in root.iter():
        if lname(cu.tag) != "CompileUnit":
            continue
        flg = None
        for el in cu.iter():
            if lname(el.tag) == "FlgNet":
                flg = el
                break
        if flg is None:
            continue
        title = ""
        for el in cu.iter():
            if lname(el.tag) == "MultilingualText" and el.get("CompositionName") == "Title":
                for it in el.iter():
                    if lname(it.tag) == "MultilingualTextItem":
                        for t in it.iter():
                            if lname(t.tag) == "Text" and t.text:
                                title = t.text.strip()
        accs, nodes, wires = {}, {}, []
        for el in flg:
            n = lname(el.tag)
            if n == "Accesses":
                for a in el:
                    if lname(a.tag) != "Access":
                        continue
                    uid = a.get("UId")
                    accs[uid] = access_label(a)
            elif n == "Parts":
                # SimaticML 里 Access 和 Part 混在同一个 <Parts> 容器里；
                # 少数版本会单独给一个 <Accesses>，两种都收。
                for p in el:
                    pn = lname(p.tag)
                    if pn == "Access":
                        accs[p.get("UId")] = access_label(p)
                    elif pn == "Part":
                        uid = p.get("UId")
                        nd = Node(uid, p.get("Name") or "?")
                        for ch in p:
                            cn = lname(ch.tag)
                            if cn in ("Negated", "NegatedPin"):
                                nd.neg.add(ch.get("Name") or "")
                            elif cn == "TemplateValue":
                                nd.tvals.append((ch.get("Name", ""),
                                                 (ch.get("Value") or (ch.text or "")).strip()))
                            elif cn == "Instance":
                                comps = [c.get("Name") for c in ch.iter()
                                         if lname(c.tag) == "Component" and c.get("Name")]
                                if comps:
                                    nd.instance = ".".join(comps)
                                nd.iscope = ch.get("Scope") or nd.iscope
                        nodes[uid] = nd
                    elif pn == "Call":
                        uid = p.get("UId")
                        nd = Node(uid, "Call")
                        for ci in p.iter():
                            cn = lname(ci.tag)
                            if cn == "CallInfo":
                                nd.call = ci.get("Name")
                                nd.instance = ci.get("BlockType")
                            elif cn == "Instance":
                                nd.instance = (ci.get("Name") or nd.instance)
                                nd.call = ci.get("Name") or nd.call
                        nodes[uid] = nd
            elif n == "Wires":
                for w in el:
                    wires.append(list(w))
        # 端点
        def ep(e):
            t = lname(e.tag)
            if t == "Powerrail":
                return ("rail",)
            if t == "IdentCon":
                return ("ident", e.get("UId"))
            if t == "NameCon":
                return ("pin", e.get("UId"), (e.get("Name") or "").lower())
            return None

        for w in wires:
            eps = [x for x in (ep(e) for e in w) if x]
            if not eps:
                continue
            # 一根线里 "IdentCon + NameCon" = 参数绑定（operand / in / pt …）
            # 注意：IdentCon 的 UId 指的是 Access，NameCon 的 UId 指的是 Part，
            # 两者编号本来就不同，不能要求相等。
            if len(eps) == 2:
                ids = [e for e in eps if e[0] == "ident"]
                pins = [e for e in eps if e[0] == "pin"]
                if len(ids) == 1 and len(pins) == 1:
                    nd, pin = nodes.get(pins[0][1]), pins[0][2]
                    if nd is not None:
                        nd.names[pin] = accs.get(ids[0][1], "?")
                    continue
            src, sinks = eps[0], eps[1:]
            if src[0] == "rail":
                for s in sinks:
                    if s[0] == "pin" and s[1] in nodes:
                        nodes[s[1]].params.setdefault("_rail", []).append(s[2])
                continue
            if src[0] != "pin" or src[1] not in nodes:
                continue
            a = nodes[src[1]]
            for s in sinks:
                if s[0] == "pin" and s[1] in nodes:
                    nodes[s[1]].src.setdefault(s[2], []).append(a)
        nets.append({"title": title, "nodes": nodes})
    return block, nets


def access_label(a) -> str:
    parts, const = [], None
    for d in a.iter():
        n = lname(d.tag)
        if n == "Component" and d.get("Name"):
            parts.append(d.get("Name"))
        elif n == "ConstantValue" and d.text:
            const = d.text.strip()
    if parts:
        return ".".join(parts)
    return const if const is not None else "?"


# --------------------------------------------------------------------------- #
# 折叠：能流 → 布尔表达式
# --------------------------------------------------------------------------- #
def is_literal(s: str) -> bool:
    if s in ("TRUE", "FALSE"):
        return True
    return bool(s) and (s[0].isdigit() or s[0] in "+-#" or s[:2].upper() in ("T#", "S#", "B#"))


def fmt(label: str) -> str:
    if label in (None, "", "?"):
        return "?"
    return label if is_literal(label) else '"%s"' % label


# 布尔 AST：('leaf', 文本) / ('not', 子) / ('and'|'or', [子...])
PREC = {"or": 1, "and": 2, "not": 3, "leaf": 4}


def _leaf(t):
    return ("leaf", t)


def _combine(kind, kids):
    flat = []
    for k in kids:
        if k is None:
            continue
        if k[0] == kind:
            flat.extend(k[1])
        else:
            flat.append(k)
    uniq, seen = [], set()
    for k in flat:
        key = render(k)
        if key not in seen:
            seen.add(key)
            uniq.append(k)
    if not uniq:
        return None
    return uniq[0] if len(uniq) == 1 else (kind, uniq)


def render(e, need=0):
    if e is None:
        return "TRUE"
    k = e[0]
    if k == "leaf":
        return e[1]
    if k == "not":
        inner = render(e[1], PREC["not"])
        # 不要用 "¬"：GBK 控制台编不出来，整条工具会在 print 时抛
        # UnicodeEncodeError: 'gbk' codec can't encode character '\xac'
        return "NOT " + inner
    sym = " · " if k == "and" else " + "
    body = sym.join(render(c, PREC[k]) for c in e[1])
    return "(" + body + ")" if PREC[k] < need else body


class Folder:
    """从电源轨往后推"能流表达式"。

    关键语义（和 TIA 一致）：
      触点的出 = 进 AND 自己（常闭取反）
      汇合块 O 的出 = 各进 OR；A 的出 = 各进 AND
      盒子的出 = 进 AND [盒子]（盒子当黑盒，只保留能流）
      线圈消费上游能流，不产生新的能流
    """

    def __init__(self, nodes):
        self.nodes = nodes
        self.unfolded = {}
        self.reads, self.writes = set(), set()
        self.stack = []

    # ---- 能流 ---------------------------------------------------------- #
    def in_power(self, nd, *pins):
        kids = []
        for pin in pins:
            for src in nd.src.get(pin, []):
                kids.append(self.out_power(src))
        return _combine("or", kids)

    def out_power(self, nd):
        if nd is None:
            return _leaf("TRUE")
        if nd.uid in self.stack:
            lab = fmt(nd.names.get("operand", ""))
            return _leaf("[反馈]%s" % lab)
        self.stack.append(nd.uid)
        try:
            return self._out(nd)
        finally:
            self.stack.pop()

    def _out(self, nd):
        k = nd.kind
        if k == "Contact":
            lab = nd.names.get("operand", "")
            self.reads.add(lab)
            term = _leaf(fmt(lab))
            if "operand" in nd.neg:
                term = ("not", term)
            return _combine("and", [self.in_power(nd, "in"), term])
        if k == "O":
            kids = [self.in_power(nd, "in%d" % i) for i in range(1, 65)]
            return _combine("or", [x for x in kids if x is not None])
        if k == "A":
            kids = [self.in_power(nd, "in%d" % i) for i in range(1, 65)]
            return _combine("and", [x for x in kids if x is not None])
        if k in COILS:
            # 线圈串在梯级里时，往下游传的是 RLO（进来的能流），不是操作数：
            # 串联的几个线圈共用同一个条件（TIA 里 (R) 链就是这么写急停复位的）。
            return self.in_power(nd, "in")
        if k in PASS_HINT:
            tag = _leaf(PASS_HINT[k])
            return _combine("and", [self.in_power(nd, "in"), tag])
        if k == "Call":
            self.unfolded[nd.uid] = "调用 %s" % (nd.call or "?")
            return _combine("and", [self.in_power(nd, "en", "in"),
                                    _leaf("[%s]" % (nd.call or "?"))])
        if k in CMP_SYM:
            a, b = nd.names.get("in1"), nd.names.get("in2")
            if a and b:
                self.reads.update(x for x in (a, b) if x)
                return _combine("and", [self.in_power(nd, "en", "in"),
                                        _leaf("(%s %s %s)" % (fmt(a), CMP_SYM[k], fmt(b)))])
            self.unfolded[nd.uid] = "%s 缺操作数" % k
        elif k in BOX_NAMES:
            # 已知盒子（Move/Add/TON…）：ENO = EN，能流原样穿过，盒子本身不当布尔项，
            # 否则 [Move][53] 这种占位符会一路污染下游条件、被反向生成写进 SCL。
            return self.in_power(nd, "en", "in", "in1")
        else:                            # 真正认不出的，点名
            self.unfolded[nd.uid] = k
        return _combine("and", [self.in_power(nd, "en", "in", "in1"),
                                _leaf("[%s][%s]" % (k, nd.uid))])

    # ---- 语句 ---------------------------------------------------------- #
    def statements(self):
        out = []
        for nd in self.nodes.values():
            if nd.kind in COILS:
                lhs = nd.names.get("operand", "?")
                self.writes.add(lhs)
                cond = render(self.in_power(nd, "in"), 0)
                mark = COILS[nd.kind]
                head = ("%s %s" % (fmt(lhs), mark)).strip()
                line = "%s <- %s" % (head, cond)
                if ('"%s"' % lhs) in cond:
                    line += "   ; 自保持"
                out.append(line)
            elif nd.kind in BOX_NAMES and (nd.src or nd.params.get("_rail")):
                # 有 EN 的盒子用 en 当能流，没有的（TON/CTU…）用 in
                flow_pins = [x for x in ("en", "en1") if x in nd.src] or ["in"]
                en = render(self.in_power(nd, *flow_pins), 0)
                params = []
                OUTP = ("out", "out1", "out2", "out3", "eno", "eno1", "q", "et")
                for pin, val in nd.names.items():
                    if pin in flow_pins:
                        continue
                    if pin in OUTP:      # 输出脚：写到哪里去
                        params.append("%s => %s" % (pin, fmt(val)))
                    else:
                        params.append("%s := %s" % (pin, fmt(val)))
                for pin, val in nd.tvals:
                    if pin:
                        params.append("%s := %s" % (pin, val))
                head = "[%s][%s]" % (nd.call or nd.kind, nd.uid)
                line = "%s <- %s" % (head, en)
                if params:
                    line += "   ; " + ", ".join(params)
                out.append(line)
        return out


def fold(path: Path, only=None):
    block, nets = parse(path)
    result = {"block": block or path.stem, "total": len(nets), "networks": []}
    for i, net in enumerate(nets, 1):
        if only and i != only:
            continue
        f = Folder(net["nodes"])
        stmts = f.statements()
        result["networks"].append({
            "index": i, "title": net["title"], "statements": stmts,
            "reads": sorted(x for x in f.reads if x and x != "?"),
            "writes": sorted(f.writes),
            "unfolded": [{"uid": u, "kind": k} for u, k in sorted(f.unfolded.items())],
        })
    return result


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("xml")
    ap.add_argument("--net", type=int, default=None)
    ap.add_argument("--json", default=None)
    ap.add_argument("-q", "--quiet", action="store_true", help="只打印未展开清单")
    a = ap.parse_args()

    p = Path(a.xml)
    if not p.exists():
        print("找不到文件：%s" % p, file=sys.stderr)
        return 2
    r = fold(p, a.net)
    if a.json:
        Path(a.json).write_text(json.dumps(r, ensure_ascii=False, indent=2), encoding="utf-8")

    only_hint = a.net is not None
    if not a.quiet:
        if only_hint:
            print("块 %s（共 %d 段，这里第 %d 段）" % (r["block"], r.get("total", 0), a.net))
        else:
            print("块 %s（%d 段）" % (r["block"], len(r["networks"])))
        for n in r["networks"]:
            print("\n段 %d %s" % (n["index"], n["title"]))
            for s in n["statements"]:
                print("  " + s)
            if n["unfolded"]:
                print("  ⚠ 未展开：" + "、".join("%s(%s)" % (u["kind"], u["uid"]) for u in n["unfolded"]))
            if n["reads"] or n["writes"]:
                print("  读: %s" % ", ".join(n["reads"][:12]))
                print("  写: %s" % (", ".join(n["writes"]) or "—"))

    total_un = sum(len(n["unfolded"]) for n in r["networks"])
    total_st = sum(len(n["statements"]) for n in r["networks"])
    print("\n合计：%d 段 / %d 条语句 / %d 处非布尔元件（只按能流参与）"
          % (len(r["networks"]), total_st, total_un), file=sys.stderr if a.quiet else sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
