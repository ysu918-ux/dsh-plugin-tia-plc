#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""s7dcl_lint —— 编译之前的第一道闸：静态检查 SIMATIC SD 文本（.s7dcl，LAD）。

为什么要有它：
    tools/lad/lad_lint.py 只能吃 FlgNet XML，也就是"导入 TIA、再导出"之后才能查；
    而 AI 生成的是 .s7dcl（文本），导入之前是黑的。导入 → 编译一轮要几十秒，
    还可能在工程里留下半成品块。这个脚本把"明显写错"的那些在导入前就挡掉。

检查码（27 个，按前缀分组；error 会挡导入，warn/info 只是提醒）：

    编码  ENC001 缺 UTF-8 BOM（中文会变乱码）   ENC002 双 BOM
          ENC003 CRLF/LF 混排（warn）
    导入  IMP001 梯级行尾多了分号（导入 Failure，编译却 0 错）
          IMP002 LAD 块里出现 BEGIN          IMP003 P_Contact（info）
          IMP004 缺 S7_BlockTitle（info）     IMP005 块号重复
          IMP006 OB 带块号（warn）            IMP007 缺同名 .s7res（warn）
          IMP008 S7_Language 没紧邻 NETWORK（warn）
    结构  SYN001 括号/块头块尾/RUNG-NETWORK 配对
          STR010 出口悬空   STR011 分支未定义   STR012 引用在前、定义在后
    电气  ELE001 空梯级（warn）  ELE002 死路（有触点没到线圈）
          ELE003 线圈无驱动       ELE004 触点接常量
          ELE005 触点没绑操作数   ELE006 功能框参数全空
    语义  SEM001 双线圈   SEM002 同一 NETWORK 里既有置位又有复位
          SEM003 同一变量普通线圈与置位/复位混用
    风格  STY000 文件里没有任何 RUNG（warn）  STY001 同一条件重复出线（info）
    其它  SCL001 块体是 SCL，本工具不判（info）

    注：电子/语义这 7 项与 `lad_lint.py`（吃 FlgNet XML）是同一批规则的两个入口 ——
    文本阶段用本工具，导入导出后用 lad_lint；口径差异见 `v5\补充\2026-11-30-*.md`。

用法：
    python s7dcl_lint.py 块.s7dcl
    python s7dcl_lint.py 目录/            # 递归查全部 .s7dcl
    python s7dcl_lint.py 块.s7dcl --json
    python s7dcl_lint.py 块.s7dcl --no-style   # 不查风格建议
    python s7dcl_lint.py --demo                # 造好/坏样本自检

退出码：0 无 error；1 有 error；2 有文件读不了。
"""
from __future__ import annotations

import argparse
import json
import re
import sys

from lad_rules import El, check_common
from dataclasses import dataclass, field
from pathlib import Path
import tempfile

# ---------------------------------------------------------------- 元件分类

CONTACT = {
    "Contact", "I_Contact", "P_Contact", "N_Contact",
    "EQ_Contact", "NE_Contact", "LT_Contact", "LE_Contact",
    "GT_Contact", "GE_Contact", "InRange", "OutRange",
}
COIL = {
    "Coil", "S_Coil", "R_Coil",
    "S_BitfieldCoil", "R_BitfieldCoil", "SetCoil", "ResetCoil",
}
# 其余带括号的（Move/Add/TON/"块名"）一律当"盒子"，算输出能力

RE_BLOCK_HEAD = re.compile(
    r"^(ORGANIZATION_BLOCK|FUNCTION_BLOCK|FUNCTION|DATA_BLOCK|TYPE)\b\s*(?P<name>\"[^\"]*\"|[A-Za-z_]\w*)?"
)
RE_BLOCK_END = re.compile(r"^END_(ORGANIZATION_BLOCK|FUNCTION_BLOCK|FUNCTION|DATA_BLOCK|TYPE)\b")
RE_RUNG = re.compile(r"^RUNG\s+(wire#[A-Za-z0-9_]+)\s*$")
RE_WIRE = re.compile(r"^(wire#[A-Za-z0-9_]+)\s*$")
RE_ELEM = re.compile(
    r'^(?P<name>(?:#?"{1,2}[^"()]+"{1,2}|#?[A-Za-z_][A-Za-z0-9_.]*)(?:\.[A-Za-z_][A-Za-z0-9_]*)*)\s*\(')
RE_END_RUNG = re.compile(r"^END_RUNG(?:\s+(wire#[A-Za-z0-9_]+))?\s*$")
RE_OPERAND = re.compile(
    r'^(?P<neg>NOT\s+)?(?P<val>"[^"]*"|#[^\s,()]+|\'[^\']*\'|-?\d+(?:\.\d+)?|[A-Za-z_][\w.]*)\s*$')

CONST_OPERAND = re.compile(r"^(TRUE|FALSE|true|false|0|1|-?\d+(?:\.\d+)?)$")

# 块接口段：VAR_INPUT ... END_VAR（里面是 SCL 风格声明，带分号，不属于 LAD 梯级）
RE_VAR_BEGIN = re.compile(r"^(VAR_INPUT|VAR_OUTPUT|VAR_IN_OUT|VAR_TEMP|VAR_STAT|VAR_DB|VAR|CONSTANT)\b")
RE_META = re.compile(r"^(VERSION|TITLE|AUTHOR|FAMILY|NAME|COMMENT|BEGIN)\b")
RE_LANG = re.compile(r'S7_Language\s*:=\s*"(LAD|SCL|STL|F_LAD)"')
RE_EDITMODE = re.compile(r'S7_EditorMode\s*:=\s*"(LAD|SCL|STL)"')


@dataclass
class Element:
    name: str
    line: int
    operand: str | None = None       # 触点/线圈的变量
    args: list[str] = field(default_factory=list)
    raw: str = ""

    @property
    def is_contact(self) -> bool:
        return self.name in CONTACT

    @property
    def is_coil(self) -> bool:
        return self.name in COIL

    @property
    def is_call(self) -> bool:
        return self.name.startswith('"')

    @property
    def is_output(self) -> bool:
        """能"结束"一条梯级的元件：线圈 / 盒子 / 块调用。"""
        return self.is_coil or (not self.is_contact and not self.name.startswith("wire#"))


@dataclass
class Rung:
    feed: str
    line: int
    net: int = 0
    elements: list[Element] = field(default_factory=list)
    wires_out: list[str] = field(default_factory=list)


@dataclass
class Issue:
    level: str        # error / warn / info
    code: str
    line: int
    msg: str

    def as_dict(self) -> dict:
        return {"level": self.level, "code": self.code, "line": self.line, "msg": self.msg}


# ---------------------------------------------------------------- 解析

class ParseError(Exception):
    def __init__(self, line: int, msg: str):
        super().__init__(msg)
        self.line = line
        self.msg = msg


def _strip_comment(line: str) -> str:
    s = line.strip()
    if s.startswith("//"):
        return ""
    return line


def _elem_at(s: str) -> tuple[str, bool] | None:
    """判断一行是不是元件/块调用行。

    SD 的标识符里嵌着引号（`""DB".tPoll1".TON(`），用正则很难写对，
    这里直接扫描：引号只在括号**外面**才有区分意义，双引号成对翻转不影响判断。
    """
    if not s:
        return None
    c0 = s[0]
    if not (c0 == '"' or c0 == "#" or c0 == "_" or c0.isalpha()):
        return None
    in_q = False
    for i, c in enumerate(s):
        if c == '"':
            in_q = not in_q
            continue
        if c == "(" and not in_q:
            name = s[:i].strip()
            # `#rSec := RUNTIME(...)` 这类是 SCL 赋值语句，不是元件
            if not name or ":=" in name or "=>" in name or ";" in name:
                return None
            return (name, True)
    return None


def parse(text: str):
    """把 .s7dcl 解析成 (rungs, issues)。语法错误抛 ParseError。"""
    text = text.lstrip("\ufeff")      # 双 BOM 由 ENC002 报，别让它变成语法错
    lines = text.splitlines()
    rungs: list[Rung] = []
    issues: list[Issue] = []

    block_stack: list[tuple[str, int]] = []
    in_network = 0
    net_no = 0
    cur: Rung | None = None
    elem: Element | None = None
    depth = 0
    annot_open = 0
    in_var = False
    lang = "LAD"
    skip_to: str | None = None

    def _lang_of(s: str) -> None:
        """注解里可能带着 `S7_Language := "SCL"`，丢掉注解前必须先读出语言。"""
        nonlocal lang, skip_to
        mL = RE_LANG.search(s)
        if not mL:
            mE = RE_EDITMODE.search(s)
            if mE and mE.group(1).upper() in ("SCL", "STL"):
                lang = mE.group(1).upper()
            return
        lang = mL.group(1)
        if lang in ("SCL", "STL") and block_stack and skip_to is None:
            skip_to = "END_" + block_stack[-1][0]

    for i, raw in enumerate(lines, 1):
        line = _strip_comment(raw)
        s = line.strip()
        if not s:
            continue

        # 注解块 { ... }：TIA 的首部/块头注解是**多行**，必须整块跳过。
        # 也要处理 `}FUNCTION_BLOCK "x"` 这种"注解在同一行收尾、后面紧跟正文"的写法。
        if annot_open:
            annot_open += s.count("{") - s.count("}")
            if annot_open > 0:
                _lang_of(s)
                continue
            annot_open = 0
            k = s.rfind("}")
            tail = s[k + 1:].strip() if k >= 0 else s
            _lang_of(s)
            if not tail:
                continue
            s = tail
        elif s.startswith("{"):
            bal = s.count("{") - s.count("}")
            if bal > 0:
                annot_open = bal
                _lang_of(s)
                continue
            k = s.rfind("}")
            tail = s[k + 1:].strip() if k >= 0 else ""
            _lang_of(s)
            if not tail:
                continue
            s = tail

        # SCL/STL 块体：一路跳到自己块的 END_xxx
        if skip_to is not None:
            if s.startswith(skip_to):
                if block_stack:
                    block_stack.pop()
                skip_to = None
                # 整块跳过时 NETWORK/END_NETWORK 也被一并跳过，这里必须归零，
                # 否则文件结尾会误报 "NETWORK 没有闭合"
                in_network = 0
                net_no = 0
                cur = None
                elem = None
                depth = 0
                continue
            if RE_BLOCK_HEAD.match(s):
                raise ParseError(i, f"{skip_to} 之前出现了新的块开始")
            continue

        # 块接口段整段跳过（声明带分号，不是梯级）
        if in_var:
            if s.startswith("END_VAR"):
                in_var = False
            continue
        if RE_VAR_BEGIN.match(s):
            in_var = True
            continue

        if RE_META.match(s):
            continue

        mL = RE_LANG.search(s)
        if mL:
            lang = mL.group(1)
            if lang in ("SCL", "STL") and block_stack:
                # SCL/STL 块的块体是语句不是梯级：整块跳过，交给 scl_lint.py
                skip_to = "END_" + block_stack[-1][0]
            continue

        # 元素参数跨行：把内容累到当前元素上，直到括号配平
        if elem is not None:
            elem.raw += "\n" + line
            depth += line.count("(") - line.count(")")
            _collect_args(elem, line)
            if depth <= 0:
                elem = None
            continue

        m = RE_BLOCK_HEAD.match(s)
        if m:
            block_stack.append((m.group(1), i))
            if cur is not None:
                raise ParseError(i, "块开始前 RUNG 没有 END_RUNG")
            continue

        if RE_BLOCK_END.match(s):
            kind = RE_BLOCK_END.match(s).group(1)
            if not block_stack:
                raise ParseError(i, f"END_{kind} 没有对应的块开始")
            top, ln = block_stack.pop()
            if top != kind:
                raise ParseError(i, f"END_{kind} 与第 {ln} 行的 {top} 不配对")
            continue

        if s == "NETWORK":
            in_network += 1
            net_no += 1
            continue
        if s == "END_NETWORK":
            if in_network <= 0:
                raise ParseError(i, "END_NETWORK 多余")
            in_network -= 1
            if cur is not None:
                raise ParseError(i, "NETWORK 结束前 RUNG 没有 END_RUNG")
            continue

        m = RE_RUNG.match(s)
        if m:
            if cur is not None:
                raise ParseError(i, "上一个 RUNG 没有 END_RUNG")
            cur = Rung(feed=m.group(1), line=i, net=net_no)
            continue

        m = RE_END_RUNG.match(s)
        if m:
            if cur is None:
                raise ParseError(i, "END_RUNG 多余")
            if m.group(1):
                # END_RUNG wire#w1：梯级末端带扇出标签
                cur.wires_out.append(m.group(1))
            rungs.append(cur)
            cur = None
            continue

        m = RE_WIRE.match(s)
        if m:
            if cur is None:
                raise ParseError(i, f"{m.group(1)} 出现在 RUNG 外面")
            cur.wires_out.append(m.group(1))
            continue

        hit = _elem_at(s)
        if hit is not None:
            name = hit[0]
            if cur is None:
                raise ParseError(i, f"元件 {name} 不在任何 RUNG 里")
            elem = Element(name=name, line=i, raw=line)
            depth = line.count("(") - line.count(")")
            _collect_args(elem, line)
            cur.elements.append(elem)
            if depth <= 0:
                elem = None
            continue

        # 其余一律当语法垃圾；但如果这个块其实是 SCL 文本（没有 pragma 声明），
        # 就整块跳过，不要拿 LAD 的尺子量它
        if block_stack and cur is None and re.search(r":=|\bTHEN\b|\bEND_IF\b|\bFOR\b|\bWHILE\b", s):
            skip_to = "END_" + block_stack[-1][0]
            issues.append(Issue("info", "SCL001", i,
                                f"{block_stack[-1][0]} 的块体是 SCL 语句：LAD 检查不适用，"
                                "这类块请用 scl_lint.py"))
            continue
        raise ParseError(i, f"不认识的行：{s[:60]}")

    if elem is not None:
        raise ParseError(elem.line, f"元件 {elem.name} 的括号没有闭合")
    if cur is not None:
        raise ParseError(cur.line, "文件结束时 RUNG 没有 END_RUNG")
    if block_stack:
        kind, ln = block_stack[-1]
        raise ParseError(ln, f"{kind} 没有对应的 END_{kind}")
    if in_network:
        raise ParseError(len(lines), "NETWORK 没有闭合")

    return rungs, issues


def _collect_args(e: Element, line: str) -> None:
    """从元素行里抽出第一个操作数和全部 `参数 := 值` 片段。"""
    body = line
    p = body.find("(")
    if p >= 0:
        body = body[p + 1:]
    body = body.replace(")", "")
    parts = [x.strip() for x in re.split(r",(?![^()]*\))", body) if x.strip()]
    for part in parts:
        if ":=" in part or "=>" in part:
            e.args.append(part)
            continue
        m = RE_OPERAND.match(part)
        if m and e.operand is None:
            e.operand = m.group("val")


# ---------------------------------------------------------------- 检查

def _import_killers(path: Path, text: str) -> list[Issue]:
    """导入层面必挂、但编译照样 0 错的写法。

    这些是从本机实战记录（`v5/补充/` 各篇 + `references/pitfalls.md` 工具坑）反推出来的：
    `ImportFromDocuments` 只把
    Failure 写在返回值里，工程照样能编译通过 —— 所以必须在导入前挡掉。
    """
    out: list[Issue] = []
    lines = text.lstrip("\ufeff").splitlines()

    blocks: list[tuple[str, str, int]] = []      # (kind, name, line)
    nums: dict[str, list[int]] = {}
    annot_depth = 0
    in_var = False
    in_rung = False
    lang = "LAD"

    for i, raw in enumerate(lines, 1):
        s = raw.strip()
        if not s:
            continue
        if annot_depth:
            annot_depth += s.count("{") - s.count("}")
            if annot_depth > 0:
                continue
            annot_depth = 0
            k = s.rfind("}")
            s = s[k + 1:].strip() if k >= 0 else s
            if not s:
                continue
        elif s.startswith("{"):
            bal = s.count("{") - s.count("}")
            mL = RE_LANG.search(s)
            if mL:
                lang = mL.group(1)
            if bal > 0:
                annot_depth = bal
                continue
            k = s.rfind("}")
            s = s[k + 1:].strip() if k >= 0 else ""
            if not s:
                continue
        if s.startswith("//"):
            continue

        if in_var:
            if s.startswith("END_VAR"):
                in_var = False
            continue
        if RE_VAR_BEGIN.match(s):
            in_var = True
            continue

        if s.startswith("RUNG"):
            in_rung = True
            continue
        if s in ("END_RUNG", "END_NETWORK"):
            in_rung = False
            continue

        if lang == "LAD":
            # 结尾分号：只可能出现在梯级里，声明区的分号是合法的
            if in_rung and s.endswith(";"):
                out.append(Issue("error", "IMP001", i,
                                 "梯级行尾分号：.s7dcl 的 LAD 里没有分号，块调用写成 `);` 会让导入 Failure"
                                 "（编译却仍 0 错，主程序一直是空的）"))
            if s == "BEGIN" or s.startswith("BEGIN "):
                out.append(Issue("error", "IMP002", i,
                                 ".s7dcl 的 LAD 块没有 BEGIN 这个关键字，删掉（SCL 块才有）"))
            if "P_Contact" in s:
                out.append(Issue("info", "IMP003", i,
                                 "P_Contact：导出件里合法（带 operand/bit 参数）；但导入侧有过 Failure 记录"
                                 "（见 pitfalls 工具坑 49–54），真失败就换 Contact + P_Trig"))

        m = RE_BLOCK_HEAD.match(s)
        if m:
            name = (m.group("name") or "").strip('"')
            blocks.append((m.group(1), name, i))
            win = "\n".join(lines[i - 1:i + 12])
            if "S7_BlockTitle" not in win:
                out.append(Issue("info", "IMP004", i,
                                 f"{m.group(1)} {name} 头部没有 S7_BlockTitle"
                                 "（导出的件常常没有、能导入；手写时建议补上便于识别）"))

        mnum = re.search(r'S7_BlockNumber\s*:=\s*"?(\d+)"?', s)
        if mnum:
            nums.setdefault(mnum.group(1), []).append(i)

    # 块号重复 → objects with ambiguous addresses
    for num, where in nums.items():
        if len(where) > 1:
            out.append(Issue("error", "IMP005", where[-1],
                             f"块号 {num} 重复（第 {where} 行）：编译报 objects with ambiguous addresses"))

    # OB 不该有块号；FB 需要同名 .s7res
    for kind, name, i in blocks:
        if kind == "ORGANIZATION_BLOCK":
            head = "\n".join(lines[i - 1:i + 10])
            if "S7_BlockNumber" in head:
                out.append(Issue("warn", "IMP006", i,
                                 f"OB {name} 不应带 S7_BlockNumber（TIA 自动分配）"))
        if kind in ("FUNCTION_BLOCK", "FUNCTION") and name:
            res = path.with_suffix(".s7res")
            if not res.exists():
                res2 = path.parent / (name + ".s7res")
                if not res2.exists():
                    out.append(Issue("warn", "IMP007", i,
                                     f"缺少同名 .s7res（{name}.s7res）：块注释导入需要，缺了可能 Failure"))

    # pragma 必须紧邻 NETWORK：先算出"哪些行在多行注解里"，再看紧邻的下一行
    pragma_in_annot = _annot_mask(lines) if "S7_Language" in text else set()
    if pragma_in_annot:
        for i, raw in enumerate(lines, 1):
            if "S7_Language" not in raw or i not in pragma_in_annot:
                continue
            nxt = ""
            for j in range(i, min(i + 10, len(lines))):   # j 是 0-based 的下一行
                if (j + 1) in pragma_in_annot:
                    continue
                t = lines[j].strip()
                if not t:
                    continue
                nxt = t
                break
            if nxt and nxt != "NETWORK":
                out.append(Issue("warn", "IMP008", i,
                                 "S7_Language 注解没有紧挨 NETWORK 行（TIA 要求紧邻）"))

    return out


def _annot_mask(lines: list[str]) -> set[int]:
    """返回所有落在 `{ ... }` 注解内的行号（1-based）。"""
    mask: set[int] = set()
    depth = 0
    for i, raw in enumerate(lines, 1):
        s = raw.strip()
        if depth:
            mask.add(i)
            depth += s.count("{") - s.count("}")
            if depth < 0:
                depth = 0
            continue
        if s.startswith("{"):
            mask.add(i)
            bal = s.count("{") - s.count("}")
            if bal > 0:
                depth = bal
    return mask


# 文本元件名 → 归一化大类（与 lad_lint 侧同一套口径，规则实体在 lad_rules.py）
_KIND = {
    "Coil": "coil", "S_Coil": "latch", "R_Coil": "reset",
    "S_BitfieldCoil": "latch", "R_BitfieldCoil": "reset",
    "P_Contact": "edge", "N_Contact": "edge",
}


def to_els(rungs) -> list[El]:
    """把 .s7dcl 的梯级归一化成 lad_rules.El（字段与 FlgNet 侧完全一致）。"""
    els: list[El] = []
    for r in rungs:
        n = len(r.elements)
        for i, e in enumerate(r.elements):
            if e.is_call:
                kind = "call"
            elif e.is_coil:
                kind = _KIND.get(e.name, "coil")
            elif e.is_contact:
                kind = _KIND.get(e.name, "contact")
            else:
                kind = "box"
            els.append(El(
                net=r.net,
                where="L%d" % e.line,
                kind=kind,
                name=e.name,
                operand=e.operand,
                args=list(e.args),
                # 文本是链式结构：第一个元件的上游是 r.feed，其余是前一个元件
                has_in=(i > 0) or (r.feed != "wire#powerrail"),
                # 末端元件只有在扇出（END_RUNG wire#wN / 单独 wire# 行）时才有下游；
                # 线圈/盒子本身把电"用掉"，触点/边沿才是死路
                has_out=(i < n - 1) or bool(r.wires_out) or e.is_output,
                first=(i == 0),
            ))
    return els


def _line_of(where: str) -> int:
    """lad_rules 的位置串（"L123"）→ 行号。"""
    w = (where or "").lstrip("L")
    return int(w) if w.isdigit() else 0


def _rule_issues(rungs) -> list[Issue]:
    """共用规则的 Issue（带 where）→ 本文件的 Issue（带行号）。"""
    return [Issue(it.level, it.code, _line_of(it.where), it.msg)
            for it in check_common(to_els(rungs))]


def lint(path: Path, text: str, style: bool = True) -> list[Issue]:
    issues: list[Issue] = []

    # 1) 编码：.s7dcl 必须 UTF-8 带 BOM，否则中文会被按 GBK 读成乱码
    try:
        raw = path.read_bytes()
        if raw.startswith(b"\xef\xbb\xbf\xef\xbb\xbf"):
            issues.append(Issue("error", "ENC002", 1,
                                "双 BOM（efbbbfefbbbf）：导入必 Failure，只用 utf-8-sig 写一次"))
        elif not raw.startswith(b"\xef\xbb\xbf"):
            issues.append(Issue("error", "ENC001", 1,
                                "缺少 UTF-8 BOM：导入 TIA 时中文会变乱码（用 utf-8-sig 另存）"))
        ncrlf = raw.count(b"\r\n")
        nlf = raw.count(b"\n") - ncrlf
        if ncrlf and nlf:
            issues.append(Issue("warn", "ENC003", 1,
                                f"换行符混用（CRLF {ncrlf} / LF {nlf}），建议统一 CRLF"))
    except OSError:
        pass

    # 2) 导入杀手：这几种写法会让 ImportFromDocuments 直接 Failure，但编译照样 0 错
    issues.extend(_import_killers(path, text))

    try:
        rungs, p_issues = parse(text)
        issues.extend(p_issues)
    except ParseError as e:
        issues.append(Issue("error", "SYN001", e.line, e.msg))
        return issues

    if not rungs:
        if not any(x.code == "SCL001" for x in issues):
            issues.append(Issue("warn", "STY000", 1, "文件里没有任何 RUNG（空块？）"))
        return issues

    defined: dict[str, int] = {}
    used: dict[str, int] = {}

    # 电源轨/扇出点：所有 wire#wN 的定义与消费
    # 定义 = 梯级末端的 `END_RUNG wire#wN` 或梯级里单独的 `wire#wN` 行
    # 消费 = 后续 `RUNG wire#wN`，或任何把 wire#wN 当参数传进功能框（REQ := wire#w1）
    for r in rungs:
        for w in r.wires_out:
            defined.setdefault(w, r.line)
        used.setdefault(r.feed, []).append(r.line)  # type: ignore[arg-type]
        for e in r.elements:
            for w in re.findall(r"wire#[A-Za-z0-9_]+", e.raw):
                used.setdefault(w, []).append(e.line)

    for w, line in defined.items():
        if w not in used:
            issues.append(Issue("warn", "STR010", line,
                                f"{w} 定义了但没有任何 RUNG 从它继续（悬空出口，等于断线）"))

    for r in rungs:
        if r.feed != "wire#powerrail" and r.feed not in defined:
            issues.append(Issue("error", "STR011", r.line,
                                f"{r.feed} 没有在别处定义（悬空分支，这一段永远得不到电）"))
        if r.feed != "wire#powerrail":
            prev = [x.line for x in rungs if r.feed in x.wires_out]
            if prev and prev[0] > r.line:
                issues.append(Issue("error", "STR012", r.line,
                                    f"{r.feed} 在后面的第 {prev[0]} 行才定义（引用在前、定义在后）"))

    # 逐段电气/语义检查：规则实现与 FlgNet 侧共用 lad_rules.py（口径只有一份）
    issues.extend(_rule_issues(rungs))
    for r in rungs:
        if not r.elements:
            issues.append(Issue("warn", "ELE001", r.line,
                                "空 RUNG（没有元件）：TIA 导出件里合法，生成件要确认不是漏写"))

    # 风格：同一条件前缀在多个电源轨支路里重复 → 应该合并成一条支路再扇出
    if style:
        seen: dict[str, list[int]] = {}
        for r in rungs:
            if r.feed != "wire#powerrail":
                continue
            prefix = [e.name + ":" + (e.operand or "") for e in r.elements if e.is_contact]
            if not prefix or r.wires_out:
                continue
            key = "|".join(prefix[:2])
            seen.setdefault(key, []).append(r.line)
        for key, where in seen.items():
            if len(where) > 1:
                issues.append(Issue("info", "STY001", where[1],
                                    f"同一条件在 {len(where)} 条支路里重复（第 {where} 行）："
                                    "按本项目规矩应收成一条支路、公共触点只写一次再扇出"))

    issues.sort(key=lambda x: (x.line, x.level))
    return issues


# ---------------------------------------------------------------- 输出

LEVEL_ORDER = {"error": 0, "warn": 1, "info": 2}


def report(path: Path, issues: list[Issue], as_json: bool, quiet_info: bool) -> int:
    errs = [i for i in issues if i.level == "error"]
    warns = [i for i in issues if i.level == "warn"]
    infos = [i for i in issues if i.level == "info"]

    if as_json:
        print(json.dumps({
            "file": str(path),
            "error": len(errs), "warn": len(warns), "info": len(infos),
            "issues": [i.as_dict() for i in issues],
        }, ensure_ascii=False, indent=2))
        return 1 if errs else 0

    print(f"\n=== {path} ===")
    for i in sorted(issues, key=lambda x: (x.line, LEVEL_ORDER[x.level])):
        if quiet_info and i.level == "info":
            continue
        mark = {"error": "!!", "warn": " ?", "info": "  "}[i.level]
        print(f"{mark} {i.code} L{i.line}: {i.msg}")
    print(f"合计：error {len(errs)} / warn {len(warns)} / info {len(infos)}")
    return 1 if errs else 0


# ---------------------------------------------------------------- demo

GOOD = '''\ufeff{
    S7_Optimized := "TRUE";
    S7_PreferredLanguage := "LAD"
}
FUNCTION_BLOCK "FB_演示"
    NETWORK
        RUNG wire#powerrail
            Contact( "启动" )
            Contact( "停车" )
            wire#w1
            Coil( "输出" )
        END_RUNG
        RUNG wire#w1
            Coil( "指示灯" )
        END_RUNG
    END_NETWORK
END_FUNCTION_BLOCK
'''

BAD = '''{
    S7_PreferredLanguage := "LAD"
}
FUNCTION_BLOCK "FB_坏"
    NETWORK
        RUNG wire#powerrail
            Contact( TRUE )
            wire#w9
            Coil( "输出" )
        END_RUNG
        RUNG wire#powerrail
            Contact( "启动" )
            Contact( "停车" )
        END_RUNG
        RUNG wire#powerrail
            Coil( "输出" )
            Coil( "输出" )
        END_RUNG
        RUNG wire#w7
            Coil( "灯" )
        END_RUNG
    END_NETWORK
END_FUNCTION_BLOCK
'''


def _scratch() -> Path:
    """样本落盘目录：优先 %TEMP%\\tia_s7dcl_lint_demo，不可写时退回脚本同目录。
    不往工具目录里写东西，工具目录是要被 check.py 冻结比对的。"""
    d = Path(tempfile.gettempdir()) / "tia_s7dcl_lint_demo"
    try:
        d.mkdir(parents=True, exist_ok=True)
        probe = d / ".w"
        probe.write_bytes(b"")
        probe.unlink()
        return d
    except Exception:
        d = Path(__file__).resolve().parent / "_demo"
        d.mkdir(parents=True, exist_ok=True)
        return d


def demo() -> int:
    d = _scratch()
    bad_rc = 0
    for name, text, expect in (("good.s7dcl", GOOD, 0), ("bad.s7dcl", BAD, 1)):
        p = d / name
        p.write_bytes(text.encode("utf-8"))   # GOOD 自带 BOM，BAD 没有
        issues = lint(p, p.read_text(encoding="utf-8-sig"))
        rc = report(p, issues, as_json=False, quiet_info=False)
        codes = {i.code for i in issues}
        ok = (rc == expect)
        print(f"  -> {'PASS' if ok else 'FAIL'}（期望 rc={expect}，实际 {rc}；{len(codes)} 种问题）")
        if not ok:
            bad_rc = 1
    print(f"\n样本目录：{d}")
    return bad_rc


def selftest() -> int:
    """变异自检：每次给 GOOD 注入一个已知"导进去必挂/必错"的写法，
    断言对应的检查码真的会报出来。这是防止改解析器时把某条闸悄悄改哑的唯一办法。
    """
    d = _scratch() / "_selftest"
    d.mkdir(parents=True, exist_ok=True)

    def m_no_bom(t: str) -> str:
        return t.lstrip("\ufeff")

    def m_dbl_bom(t: str) -> str:
        return "\ufeff" + t

    def m_crlf(t: str) -> str:
        lines = t.split("\n")
        return "\r\n".join(lines[:4]) + "\n" + "\n".join(lines[4:])

    def m_semicolon(t: str) -> str:
        return t.replace('Coil( "输出" )', 'Coil( "输出" );', 1)

    def m_dup_end(t: str) -> str:
        return t + "END_FUNCTION_BLOCK\n"

    def m_undef_wire(t: str) -> str:
        return t.replace("RUNG wire#w1", "RUNG wire#w7", 1)

    def m_no_contact(t: str) -> str:
        return (t.replace('            Contact( "启动" )\n', "")
                 .replace('            Contact( "停车" )\n', ""))

    def m_double_coil(t: str) -> str:
        return t.replace('Coil( "指示灯" )', 'Coil( "输出" )', 1)

    def m_const_contact(t: str) -> str:
        return t.replace('Contact( "启动" )', "Contact( TRUE )", 1)

    def m_dangling_out(t: str) -> str:
        return t.replace("            wire#w1\n", "            wire#w8\n", 1)

    def m_no_res(t: str) -> str:
        return t

    cases = [
        ("缺 BOM", m_no_bom, "ENC001", 1),
        ("双 BOM", m_dbl_bom, "ENC002", 1),
        ("CRLF/LF 混用", m_crlf, "ENC003", 0),
        ("梯级行尾加分号", m_semicolon, "IMP001", 1),
        ("重复 END", m_dup_end, "SYN001", 1),
        ("引用未定义 wire", m_undef_wire, "STR011", 1),
        ("线圈没有触点驱动", m_no_contact, "ELE003", 1),
        ("同一变量两个普通线圈", m_double_coil, "SEM001", 1),
        ("触点接常量", m_const_contact, "ELE004", 1),
        ("出口 wire 悬空", m_dangling_out, "STR010", 0),
        ("缺同名 .s7res", m_no_res, "IMP007", 0),
    ]
    fails = 0
    print("=== 变异自检（每个变异必须报出指定检查码）===")
    for i, (title, fn, code, _rc) in enumerate(cases, 1):
        sub = d / f"c{i:02d}"
        sub.mkdir(exist_ok=True)
        text = fn(GOOD)
        p = sub / "mut.s7dcl"
        p.write_bytes(text.encode("utf-8"))
        if code != "IMP007":
            (sub / "mut.s7res").write_bytes(b"\xef\xbb\xbf{}")   # 只有 IMP007 那条故意不放
        got = {x.code for x in lint(p, p.read_text(encoding="utf-8-sig"))}
        ok = code in got
        if not ok:
            fails += 1
        print(f"  [{'PASS' if ok else 'FAIL'}] {title:<18} 期望 {code}，实得 {sorted(got) or '无'}")
    print(f"\n{len(cases) - fails}/{len(cases)} 通过；变异样本在 {d}")
    return 1 if fails else 0


# ---------------------------------------------------------------- main

_OWN_CODES = """\
ENC001 缺 UTF-8 BOM（error）        ENC002 双 BOM（error）
ENC003 换行符 CRLF/LF 混用（warn）
IMP001 梯级行尾分号（error，导入 Failure）   IMP002 LAD 块里出现 BEGIN
IMP003 P_Contact（info，导入常失败）        IMP004 缺 S7_BlockTitle（info）
IMP005 块号重复（error）                    IMP006 OB 带块号（warn）
IMP007 缺同名 .s7res（warn）                IMP008 S7_Language 未紧邻 NETWORK（warn）
SYN001 括号/块头尾/RUNG 配对                 STR010 出口 wire 悬空
STR011 分支 wire 未定义                       STR012 引用在前、定义在后
STY000 文件里没有 RUNG（warn）                STY001 同条件重复支线（info）
SCL001 块体是 SCL，跳过（info）"""


def iter_files(target: Path):
    if target.is_dir():
        yield from sorted(target.rglob("*.s7dcl"))
    else:
        yield target


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="静态检查 .s7dcl（LAD 文本）")
    ap.add_argument("path", nargs="?", help=".s7dcl 文件或目录")
    ap.add_argument("--json", action="store_true", help="机读输出")
    ap.add_argument("--no-style", action="store_true", help="不查风格建议")
    ap.add_argument("--quiet-info", action="store_true", help="不打印 info")
    ap.add_argument("--demo", action="store_true", help="用内置好/坏样本自检")
    ap.add_argument("--selftest", action="store_true", help="变异自检：验证每条检查真的会报")
    ap.add_argument("--codes", action="store_true", help="打印检查码表后退出")
    args = ap.parse_args(argv)

    if args.demo:
        return demo()
    if args.selftest:
        return selftest()
    if args.codes:
        from lad_rules import codes_text
        print("编码/导入/结构/风格（本文件）:\n")
        for line in _OWN_CODES.splitlines():
            print("  " + line)
        print("\n电气/语义（与 FlgNet 侧共用 lad_rules.py；按 NETWORK 判）:\n")
        print(codes_text(skip_prefixes=("GRA",)))
        print("\n  GRA001–007 只在 FlgNet 侧（lad_lint.py）报：电源轨可达、汇合块、使能、"
              "参数未赋值要看图，文本里没有接线信息。")
        return 0
    if not args.path:
        ap.error("需要一个 .s7dcl 文件或目录（或 --demo）")

    target = Path(args.path)
    files = list(iter_files(target))
    if not files:
        print(f"没有找到 .s7dcl：{target}", file=sys.stderr)
        return 2

    rc = 0
    for f in files:
        try:
            text = f.read_text(encoding="utf-8-sig")
        except OSError as e:
            print(f"读不了 {f}: {e}", file=sys.stderr)
            rc = 2
            continue
        issues = lint(f, text, style=not args.no_style)
        rc = max(rc, report(f, issues, args.json, args.quiet_info))
    return rc


if __name__ == "__main__":
    sys.exit(main())
