#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
lad_rules.py — LAD 检查规则的**唯一实现**，FlgNet XML 与 .s7dcl 文本共用。

为什么要有这一层
----------------
`lad_lint.py` 吃导入后导出的 FlgNet XML，`s7dcl_lint.py` 吃导入前的 .s7dcl 文本。
2026-11-30 之前两边各自写了一遍电气/语义检查：7 项一一对应、口径却不一样
（"双线圈"一个按 NETWORK 判、一个按整文件判；同一段程序过两个工具结论相反）。
现在两个解析器只负责把输入**归一化**成下面的 `El` 列表，检查只在这里写一遍，
码、级别、措辞都只有一份，所以两边结果必然一致、报告也能直接合并去重。

用法（各自解析出自己的 El 后）
------------------------------
    from lad_rules import El, check_common, check_graph, CODES
    issues = check_common(els)          # 文本 / 图都适用的电气与语义检查
    issues += check_graph(els)          # 只有图结构才查得出来的（电源轨可达性等）

码表
----
    电气  ELE001 空网络        ELE002 死路（有触点没到线圈）  ELE003 线圈无驱动
          ELE004 触点接常量    ELE005 没绑定操作数            ELE006 参数全空
    语义  SEM001 双线圈        SEM002 同一 NETWORK 里既有 S 又有 R
          SEM003 同变量普通线圈与 S/R 混用
    图    GRA001 未接电源轨    GRA002 孤立元件  GRA003 梯级断开
          GRA004 汇合块输入不足 GRA005 汇合块无输出 GRA006 功能块未使能
          GRA007 参数未赋值
"""
from dataclasses import dataclass, field

# 元件大类：contact 触点 / coil 普通线圈 / latch 置位 / reset 复位 /
# edge 边沿 / join 汇合块(O,A) / box 功能框 / call 块调用 / unknown
COIL_KINDS = ("coil", "latch", "reset")
CONTACT_KINDS = ("contact", "edge")

CONST_OPERAND = {"TRUE", "FALSE", "true", "false", "1", "0"}

CODES = {
    "ELE001": ("warn", "空网络：这个 NETWORK 里没有任何元件"),
    "ELE002": ("error", "死路：有触点到不了线圈/盒子，电流无处可去"),
    "ELE003": ("warn", "线圈无驱动：线圈直接挂在电源轨上，等于常通"),
    "ELE004": ("warn", "触点接常量：这一支路的逻辑是死的"),
    "ELE005": ("warn", "没绑定操作数：元件没写变量"),
    "ELE006": ("info", "参数全空：像是没填的骨架"),
    "SEM001": ("warn", "双线圈：同一 NETWORK 里同一变量被多个普通线圈写，后者覆盖前者"),
    "SEM002": ("info", "置位复位同段：同一 NETWORK 里同一变量既有 S 又有 R，互斥要人确认"),
    "SEM003": ("warn", "同变量普通线圈与置位/复位混用，谁赢取决于扫描顺序"),
    "GRA001": ("error", "未接电源轨：元件没有从电源轨接进来，这条梯级不会得电"),
    "GRA002": ("warn", "孤立元件：前后都没接线"),
    "GRA003": ("error", "梯级断开：上游没有连到电源轨"),
    "GRA004": ("warn", "汇合块输入不足：OR/AND 少于 2 个输入"),
    "GRA005": ("error", "汇合块无输出：OR/AND 后面没接东西"),
    "GRA006": ("warn", "功能块未使能：EN 没接到能流，块不会执行"),
    "GRA007": ("warn", "参数未赋值：引脚空着"),
}


@dataclass
class El:
    """归一化后的一个元件。两个解析器填同一套字段，检查只看这些字段。"""
    net: int                    # NETWORK 序号（1 起）
    where: str                  # 位置：文本是 "L123"，图是 UId
    kind: str                   # contact/coil/latch/reset/edge/join/box/call/unknown
    name: str = ""              # 原始元件名（Contact / S_Coil / Move / "X轴" …）
    operand: str | None = None  # 触点/线圈的变量
    args: list[str] = field(default_factory=list)   # 参数原文（用于"参数全空"判定）
    pins: dict[str, str] = field(default_factory=dict)      # 图：引脚 → 值
    sections: dict[str, str] = field(default_factory=dict)  # 图：Call 的引脚分区
    has_in: bool = True         # 有上游（不是直接挂电源轨）
    has_out: bool = True        # 有下游（下一个元件 / 扇出线 / 自身消耗）
    reaches_rail: bool = True   # 图：能沿连线走回电源轨
    n_in: int = 0               # 汇合块实际接入的输入数
    first: bool = False         # 本梯级/本段第一个元件


@dataclass
class Issue:
    level: str
    code: str
    net: int
    where: str
    msg: str

    def as_dict(self):
        return {"level": self.level, "code": self.code, "net": self.net,
                "where": self.where, "msg": self.msg}

    def __str__(self):
        return "[%s] 段 %d %s %s：%s" % (self.level, self.net, self.code, self.where, self.msg)


def _op(el):
    return (el.operand or "").strip().strip('"')


def _var(el):
    return (el.operand or "").strip().strip('"')


def check_common(els):
    """文本、图都适用的检查。els 必须是同一个块（或同一批 NETWORK）的元件。"""
    out = []
    by_net = {}
    for el in els:
        by_net.setdefault(el.net, []).append(el)

    for el in els:
        # 死路：触点/边沿这一支到头了，既没有下一个元件也没有扇出
        if el.kind in CONTACT_KINDS and not el.has_out:
            out.append(Issue("error", "ELE002", el.net, el.where,
                             "%s 后面没接任何东西（死路）：电流走不到线圈" % (el.name or el.kind)))
        # 线圈无驱动
        if el.kind in COIL_KINDS and not el.has_in:
            out.append(Issue("warn", "ELE003", el.net, el.where,
                             "线圈 %s 直接挂在电源轨上，没有触点驱动（常通）" % (_var(el) or "?")))
        # 触点接常量
        if el.kind == "contact" and _op(el) and _op(el).upper() in CONST_OPERAND:
            out.append(Issue("warn", "ELE004", el.net, el.where,
                             "触点接常量 %s：等于被常通/常断，这一支路的逻辑是死的" % el.operand))
        # 没绑定操作数
        if el.kind in ("contact", "edge") + COIL_KINDS and not _var(el) and not el.args:
            out.append(Issue("warn", "ELE005", el.net, el.where,
                             "%s 没绑定操作数" % (el.name or el.kind)))
        # 参数全空（骨架）
        if el.kind in ("box", "call") and el.args and all(
                a.split(":=")[-1].split("=>")[-1].strip() == "" for a in el.args):
            out.append(Issue("info", "ELE006", el.net, el.where,
                             "%s 的所有参数都空着（可能是没填的骨架）" % el.name))

    # 语义：一律按 NETWORK 判（一段置位、另一段复位是正常写法）
    plain, latch, setv, resetv = {}, {}, {}, {}
    for el in els:
        var = _var(el)
        if not var or el.kind not in COIL_KINDS:
            continue
        key = (el.net, var)
        if el.kind == "coil":
            plain.setdefault(key, []).append(el)
        elif el.kind == "latch":
            latch.setdefault(key, []).append(el)
            setv.setdefault(key, []).append(el)
        elif el.kind == "reset":
            latch.setdefault(key, []).append(el)
            resetv.setdefault(key, []).append(el)

    for (net, var), items in plain.items():
        if len(items) > 1:
            out.append(Issue("warn", "SEM001", net, items[-1].where,
                             "双线圈：%s 在同一段被 %d 个普通线圈写，后者覆盖前者（%s）"
                             % (var, len(items), "、".join(i.where for i in items))))
    for (net, var), s_items in setv.items():
        r_items = resetv.get((net, var), [])
        if r_items:
            out.append(Issue("info", "SEM002", net, s_items[0].where,
                             "置位复位同段：%s 在本段既有 S（%s）又有 R（%s），同一段里 S/R 互斥要人确认"
                             % (var, "、".join(i.where for i in s_items),
                                "、".join(i.where for i in r_items))))
    for (net, var), p_items in plain.items():
        l_items = latch.get((net, var), [])
        if l_items:
            out.append(Issue("warn", "SEM003", net, p_items[0].where,
                             "同一个变量 %s 在本段既有普通线圈（%s）又有置位/复位（%s），"
                             "最后谁赢取决于扫描顺序"
                             % (var, "、".join(i.where for i in p_items),
                                "、".join(i.where for i in l_items))))
    return out


def check_graph(els):
    """只有图结构（FlgNet）才查得出来的项：电源轨可达性、汇合块、使能。"""
    out = []
    for el in els:
        if not el.reaches_rail:
            if not el.has_in and el.has_out:
                out.append(Issue("error", "GRA001", el.net, el.where,
                                 "%s 没有从电源轨接进来，这条梯级不会得电" % (el.name or el.kind)))
            elif el.has_in:
                out.append(Issue("error", "GRA003", el.net, el.where,
                                 "%s 上游没有连到电源轨" % (el.name or el.kind)))
        if not el.has_in and not el.has_out:
            out.append(Issue("warn", "GRA002", el.net, el.where,
                             "%s 前后都没接线" % (el.name or el.kind)))
        if el.kind == "join":
            if el.n_in < 2:
                out.append(Issue("warn", "GRA004", el.net, el.where,
                                 "%s 只有 %d 个输入，至少要 2 个" % (el.name, el.n_in)))
            if not el.has_out:
                out.append(Issue("error", "GRA005", el.net, el.where,
                                 "%s 后面没接东西" % (el.name or "OR/AND")))
        if el.kind in ("box", "call") and not el.has_in:
            out.append(Issue("warn", "GRA006", el.net, el.where,
                             "%s 的 EN 没接到能流，块不会执行" % (el.name or el.kind)))
        if el.kind == "call":
            for nm, sec in el.sections.items():
                if sec == "Input" and nm not in el.pins:
                    out.append(Issue("warn", "GRA007", el.net, el.where,
                                     "输入参数 %s 没接" % nm))
        elif el.kind in ("box", "join"):
            for pin, val in el.pins.items():
                if pin in ("en", "eno", "out"):
                    continue
                if val == "":
                    out.append(Issue("warn", "GRA007", el.net, el.where,
                                     "引脚 %s 没接" % pin))
    return out


def codes_text(skip_prefixes=()):
    """给 --codes 用：码 → (默认级别, 一句话)。

    文本侧（s7dcl_lint）拿不到电源轨/汇合关系，产不出 GRA 那 7 个码，
    传 skip_prefixes=("GRA",) 免得它宣称自己会查却从来不报。
    """
    items = [(k, v) for k, v in sorted(CODES.items())
             if not any(k.startswith(p) for p in skip_prefixes)]
    return "\n".join("  %s  [%s]  %s" % (k, v[0], v[1]) for k, v in items)
