"""梯形图 → SCL 反向生成（T048 · v4 功能框展开版）。

用途：把 LAD 块里"这几条梯级在做什么"落成可以读、可以 diff、可以搬进新工程的 SCL 语句。
走 AST → SCL 的 IR 路线：复用 `lad_fold.py` 的能流折叠（触点 AND / 汇合 OR / 取反 NOT）。

v4 增强：
  - 常用标准功能框自动展开为可执行 SCL：Move/MOVE、Add/Sub/Mul/Div、Limit、Sel、
    以及 IEC 定时器 TON/TOF/TP/TONR（按西门子规范在条件外调用，IN := <条件>，避免 IF 内冻结定时器）；
  - 认不出的元件/复杂自定义调用仍在原位留「未生成」注释并在结尾汇总（绝不静默丢弃）。

校验门：`--check` 检查括号/IF-END_IF 配对、语句以 `;` 结尾；不过就退出码 6。

用法：
  python lad_to_scl.py 块.xml              # 打到屏幕
  python lad_to_scl.py 块.xml -o out.scl --check  # 落文件并校验
  python lad_to_scl.py 块.xml --net 5      # 只看第 5 段
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import lad_fold as F  # noqa: E402

SCL_PREC = {"or": 1, "and": 2, "not": 3, "leaf": 4}
COIL_KINDS = {"Coil": "", "SCoil": "S", "RCoil": "R"}
ARITH_OPS = {"Add": "+", "Sub": "-", "Mul": "*", "Div": "/"}
CMP_OPS = {"Ge": ">=", "Le": "<=", "Gt": ">", "Lt": "<", "Eq": "=", "Ne": "<>"}
TIMER_BOXES = {"TON", "TOF", "TP", "TONR"}
# lad_fold 用 [P]/[N]/[Box][UId]/[反馈] 这类记号表示"这里有个没法折成布尔的元件"。
# 它们只是给人看的占位符，绝不能原样落进 SCL。
RE_PSEUDO = re.compile(r"\[[^\]\s]+\]")


def has_pseudo(cond: str) -> bool:
    return bool(RE_PSEUDO.search(cond or ""))


def render_scl(e, need=0) -> str:
    """布尔 AST → SCL 表达式。叶子已经由 lad_fold.fmt() 加了引号/字面量。"""
    if e is None:
        return "TRUE"
    k = e[0]
    if k == "leaf":
        return e[1]
    if k == "not":
        inner = render_scl(e[1], SCL_PREC["not"] + 1)
        if e[1][0] in ("and", "or"):
            inner = "(" + render_scl(e[1], 0) + ")"
        return "NOT " + inner
    op = " AND " if k == "and" else " OR "
    body = op.join(render_scl(c, SCL_PREC[k]) for c in e[1])
    return "(" + body + ")" if SCL_PREC[k] < need else body


def _pin(nd, *candidates: str) -> str | None:
    low_map = {k.lower(): v for k, v in nd.names.items()}
    for c in candidates:
        if c.lower() in low_map:
            return F.fmt(low_map[c.lower()])
    return None


def _emit_box(nd, cond: str, idx: int) -> tuple[list[str], list[str]] | None:
    """尝试把标准功能框展开为可执行 SCL；不支持时返回 None 交由兜底。"""
    kind = nd.kind
    lines: list[str] = []
    todo: list[str] = []

    if kind in ("Move", "MOVE"):
        src = _pin(nd, "in")
        outs = [F.fmt(v) for k, v in nd.names.items() if k.lower().startswith("out")]
        if src and outs:
            if cond == "TRUE":
                for o in outs:
                    lines.append(f"{o} := {src};")
            else:
                lines.append(f"IF {cond} THEN")
                for o in outs:
                    lines.append(f"    {o} := {src};")
                lines.append("END_IF;")
            return lines, todo

    if kind in ARITH_OPS:
        op = ARITH_OPS[kind]
        a = _pin(nd, "in1")
        b = _pin(nd, "in2")
        out = _pin(nd, "out", "out1")
        if a and b and out:
            stmt = f"{out} := {a} {op} {b};"
            if cond == "TRUE":
                lines.append(stmt)
            else:
                lines.append(f"IF {cond} THEN")
                lines.append(f"    {stmt}")
                lines.append("END_IF;")
            return lines, todo

    if kind in TIMER_BOXES:
        # 铁律：IEC 定时器必须在条件外调用（IN := cond），不能包进 IF 里否则断电不清零
        raw = (getattr(nd, "instance", None) or nd.names.get("_instance")
               or f"inst_{kind}_{nd.uid}")
        local = (getattr(nd, "iscope", "") == "LocalVariable") or raw.startswith("#")
        if raw.startswith(('"', "#")):
            inst = raw
        else:
            inst = ("#" + raw) if local else ('"' + raw + '"')
        pt = _pin(nd, "pt") or "T#0ms"
        q_out = _pin(nd, "q")
        et_out = _pin(nd, "et")
        call_args = [f"IN := {cond}", f"PT := {pt}"]
        if q_out:
            call_args.append(f"Q => {q_out}")
        if et_out:
            call_args.append(f"ET => {et_out}")
        lines.append(f"{inst}({', '.join(call_args)}); // {kind}")
        return lines, todo

    if kind == "Limit":
        mn, inp, mx, out = _pin(nd, "mn", "min"), _pin(nd, "in"), _pin(nd, "mx", "max"), _pin(nd, "out")
        if mn and inp and mx and out:
            stmt = f"{out} := LIMIT(MN := {mn}, IN := {inp}, MX := {mx});"
            if cond == "TRUE":
                lines.append(stmt)
            else:
                lines.extend([f"IF {cond} THEN", f"    {stmt}", "END_IF;"])
            return lines, todo

    if kind == "Sel":
        g, in0, in1, out = _pin(nd, "g"), _pin(nd, "in0"), _pin(nd, "in1"), _pin(nd, "out")
        if g and in0 and in1 and out:
            stmt = f"{out} := SEL(G := {g}, IN0 := {in0}, IN1 := {in1});"
            if cond == "TRUE":
                lines.append(stmt)
            else:
                lines.extend([f"IF {cond} THEN", f"    {stmt}", "END_IF;"])
            return lines, todo

    if kind in CMP_OPS:
        op = CMP_OPS[kind]
        a, b = _pin(nd, "in1"), _pin(nd, "in2")
        if a and b:
            lines.append(f"// 比较触点 ({a} {op} {b}) 已折入下游能流（UId {nd.uid}）")
            return lines, todo

    return None


def network_scl(net, idx) -> tuple[list[str], list[str]]:
    """一个网络 → (SCL 行, 未支持元件说明)。"""
    lines, todo = [], []
    title = (net["title"] or "").strip()
    lines.append("// ---- 段 %d%s" % (idx, ("  " + title) if title else ""))
    folder = F.Folder(net["nodes"])
    for nd in net["nodes"].values():
        if nd.kind in COIL_KINDS:
            lhs = F.fmt(nd.names.get("operand", "?"))
            cond = render_scl(folder.in_power(nd, "in"))
            neg = "operand" in getattr(nd, "neg", {})
            if has_pseudo(cond):
                # 条件里有没折开的元件：宁可留注释，也不产出编不过的 SCL
                lines.append("// 未生成 %s %s <- %s（条件含未展开元件）"
                             % (lhs, COIL_KINDS.get(nd.kind) or "Coil", cond))
                for tok in RE_PSEUDO.findall(cond):
                    todo.append("段 %d 的 %s 被 %s 挡住" % (idx, lhs, tok))
                continue
            kind = nd.kind
            if kind == "Coil":
                expr = ("NOT (" + cond + ")") if neg else cond
                lines.append("%s := %s;" % (lhs, expr))
            else:
                mark = COIL_KINDS[kind]
                c = ("NOT (" + cond + ")") if neg else cond
                lines.append("IF %s THEN %s := %s; END_IF; // (%s)" % (c, lhs, "TRUE" if mark == "S" else "FALSE", mark))
        elif nd.kind == "Call":
            flow = [x for x in ("en", "en1") if x in nd.src] or ["in"]
            cond = render_scl(folder.in_power(nd, *flow))
            args = ", ".join("%s := %s" % (pin, F.fmt(val)) for pin, val in nd.names.items() if pin not in flow)
            lines.append("IF %s THEN // 调用 %s(%s)" % (cond, nd.call or "?", args))
            lines.append("    ; // 调用体未生成（实例 %s，UId %s）" % (nd.names.get("_instance", "") or "未识别", nd.uid))
            lines.append("END_IF;")
            todo.append("调用 %s（段 %d）" % (nd.call or "?", idx))
        elif nd.kind in F.BOX_NAMES:
            flow = [x for x in ("en", "en1") if x in nd.src] or ["in"]
            cond = render_scl(folder.in_power(nd, *flow))
            if has_pseudo(cond):
                lines.append("// 未生成 %s（UId %s，段 %d）：条件含未展开元件 -> %s"
                             % (nd.kind, nd.uid, idx, cond))
                for tok in RE_PSEUDO.findall(cond):
                    todo.append("段 %d 的 %s 被 %s 挡住" % (idx, nd.kind, tok))
                continue
            emitted = _emit_box(nd, cond, idx)
            if emitted is not None:
                b_lines, b_todo = emitted
                lines.extend(b_lines)
                todo.extend(b_todo)
                continue
            args = []
            for pin, val in nd.names.items():
                if pin in flow:
                    continue
                args.append("%s := %s" % (pin, F.fmt(val)))
            for pin, val in nd.tvals:
                if pin:
                    args.append("%s := %s" % (pin, val))
            lines.append("IF %s THEN // %s(%s)" % (cond, nd.kind, ", ".join(args) if args else "无参"))
            lines.append("    ; // 盒子体未生成（%s，UId %s）" % (nd.kind, nd.uid))
            lines.append("END_IF;")
            todo.append("盒子 %s（段 %d）" % (nd.kind, idx))
        elif nd.kind in ("Contact", "O", "A", "PBox", "NBox"):
            continue
        else:
            lines.append("// 未支持的元件 %s（UId %s，段 %d）" % (nd.kind, nd.uid, idx))
            todo.append("元件 %s（段 %d）" % (nd.kind, idx))
    lines.append("")
    return lines, todo


def validate(text: str) -> list[str]:
    errs = []
    depth = 0
    ifs = 0
    for no, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("//"):
            continue
        code = line.split("//")[0].strip()
        if RE_PSEUDO.search(code):
            errs.append("第 %d 行残留伪记号（不可编译）：%s" % (no, RE_PSEUDO.search(code).group(0)))
        depth += code.count("(") - code.count(")")
        if depth < 0:
            errs.append("第 %d 行括号提前闭合" % no)
            depth = 0
        if code.upper().startswith("IF "):
            ifs += 1
        if "END_IF;" in code:
            ifs -= 1
            if ifs < 0:
                errs.append("第 %d 行 END_IF 多余" % no)
                ifs = 0
        structural = (
            code.upper().startswith(("IF ", "ELSE", "END_IF", "CASE", "END_CASE"))
            or code.upper().endswith(("THEN", "ELSE", "DO"))
        )
        if code and not code.endswith(";") and not structural:
            errs.append("第 %d 行没有以 ; 结尾：%s" % (no, code[:50]))
    if depth:
        errs.append("括号没有配平（还差 %d 个）" % depth)
    if ifs:
        errs.append("IF 没有配平（还差 %d 个 END_IF）" % ifs)
    return errs


def main() -> int:
    ap = argparse.ArgumentParser(description="梯形图 → SCL 反向生成（v4）")
    ap.add_argument("xml")
    ap.add_argument("-o", "--out", help="写到文件（默认打到屏幕）")
    ap.add_argument("--net", type=int, default=None, help="只转这一段")
    ap.add_argument("--check", action="store_true", help="过校验门，不过就退出码 6")
    ap.add_argument("--title", default="", help="输出文件头部标题")
    a = ap.parse_args()

    block, nets = F.parse(Path(a.xml))
    if not nets:
        print("这个 XML 里没有程序段（不是 LAD/FBD 块？）")
        return 1

    out = [
        "// 由 lad_to_scl.py (v4) 从 %s 反向生成（%s）" % (Path(a.xml).name, a.title or "LAD → SCL"),
        "// 这是块体内的一段语句，用于对读/迁移/评审；跨块引用与块接口仍需人工核对。",
        "",
    ]
    todo_all = []
    for i, net in enumerate(nets, 1):
        if a.net and i != a.net:
            continue
        lines, todo = network_scl(net, i)
        out += lines
        todo_all += todo

    if todo_all:
        out += ["// ---- 未生成的元件（需人工补）----"]
        out += ["// · " + t for t in todo_all]
        out.append("")

    text = "\n".join(out) + "\n"
    errs = validate(text)
    if a.check and errs:
        print("校验不过，未写出文件：")
        for e in errs:
            print("  ! " + e)
        return 6
    if errs:
        print("（校验提示，%d 条）" % len(errs))
        for e in errs:
            print("  ! " + e)

    if a.out:
        Path(a.out).write_text(text, encoding="utf-8-sig")
        print("已写出：%s（%d 行）" % (a.out, len(text.splitlines())))
    else:
        print(text)
    print("块 %s：%d 段，未生成元件 %d 个" % (block, len(nets), len(todo_all)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
