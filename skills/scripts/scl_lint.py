# -*- coding: utf-8 -*-
"""SCL 静态检查器（v5：14 条核心规则 + 可选西门子官方 Styleguide V2.1.0 + JUnit CI 报告）。

核心 14 条规则（默认全开）：
  1. 除零               `/ 0`、`MOD 0`
  2. REAL 等值比较      `#r = 0.0` 浮点精确比较
  3. CASE 缺 ELSE       未命中分支时值保持旧值
  4. 读在写之前         标量变量首次出现即被读
  5. RUNTIME 缺 MEM     `RUNTIME()` 必须带 `MEM :=`
  6. 自赋值             `#x := #x;`
  7. REAL_TO_INT 截断   显式截断提醒
  8. 未使用变量         声明但未在块体使用
  9. 绝对地址           `%I/%Q/%M/%DB` 禁止写进块
 10. 空分支             `THEN END_IF` / `ELSE END_IF`
 11. 未被调用的块       跨文件扫描（info）
 12. 非 ASCII 字符      代码区混入中文/全角符号
 13. 保留字作标识符     IEC/TIA 保留字不可作变量名
 14. 缺 BOM            含非 ASCII（中文注释/块名）却无 UTF-8 BOM，TIA 按 GBK 读会乱码

可选扩展（`--styleguide`，对齐 Siemens Programming Styleguide V2.1.0）：
  SG01 静态变量命名     `VAR` / `VAR_STAT` 建议使用 `stat`（或实例 `inst`）前缀
  SG02 临时变量命名     `VAR_TEMP` 建议使用 `temp` 前缀
  SG03 块内禁直访全局DB FB/FC 内禁止硬访问 `"DB_..."`（破坏块独立性与复用性）
  SG04 块命名前缀       建议按 `FB_`/`FC_`/`OB_`/`DB_` 或 `LBC_`/`LGF_` 命名
  SG05 复杂入参传值     结构体/数组作为 `VAR_INPUT` 建议改 `VAR_IN_OUT` 避免每周期拷贝

用法：
  python scl_lint.py 文件.scl [更多.scl...] [--json] [--styleguide] [--junit out.xml]
  python scl_lint.py 目录/ --styleguide --junit lint-report.xml
退出码：有 error 时为 1（可进门禁）。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

RE_BLOCK = re.compile(
    r"\b(FUNCTION_BLOCK|FUNCTION|ORGANIZATION_BLOCK|DATA_BLOCK)\b\s*\"?([A-Za-z_][\w]*)\"?",
    re.I,
)
RE_SECTION = re.compile(
    r"^\s*(VAR_INPUT|VAR_OUTPUT|VAR_IN_OUT|VAR_TEMP|VAR_STAT|VAR)\b", re.I | re.M
)
RE_DECL = re.compile(r"^\s*([A-Za-z_][\w]*(?:\s*,\s*[A-Za-z_][\w]*)*)\s*:\s*([^;]+);", re.M)
RE_REAL_TYPES = re.compile(r"\b(L?REAL)\b", re.I)
RE_INT_CALL = re.compile(r"\b(REAL_TO_INT|REAL_TO_DINT|REAL_TO_SINT|REAL_TO_UINT|TRUNC)\b", re.I)
RE_RUNTIME = re.compile(r"\bRUNTIME\s*\(", re.I)
RE_CASE = re.compile(r"\bCASE\b(.*?)\bEND_CASE\b", re.I | re.S)
RE_VAR_USE = re.compile(r"#([A-Za-z_]\w*)")
RE_NAMED_ARG = re.compile(r"[A-Za-z_]\w*\s*:=\s*$")

SCALAR_TYPES = {
    "BOOL", "BYTE", "WORD", "DWORD", "LWORD", "SINT", "USINT", "INT", "UINT",
    "DINT", "UDINT", "LINT", "ULINT", "REAL", "LREAL", "TIME", "LTIME",
    "S5TIME", "CHAR", "WCHAR", "DATE", "TOD", "LTOD", "DTL",
}

RESERVED_WORDS = {
    "IF", "THEN", "ELSIF", "ELSE", "END_IF", "CASE", "OF", "END_CASE",
    "FOR", "TO", "BY", "DO", "END_FOR", "WHILE", "END_WHILE",
    "REPEAT", "UNTIL", "END_REPEAT", "CONTINUE", "EXIT", "RETURN", "GOTO",
    "AND", "OR", "XOR", "NOT", "MOD", "DIV",
    "FUNCTION", "FUNCTION_BLOCK", "ORGANIZATION_BLOCK", "DATA_BLOCK",
    "TYPE", "STRUCT", "END_STRUCT", "ARRAY", "END_TYPE", "PROGRAM", "BEGIN",
    "VAR", "VAR_INPUT", "VAR_OUTPUT", "VAR_IN_OUT", "VAR_TEMP",
    "VAR_STAT", "VAR_GLOBAL", "END_VAR",
    "BOOL", "BYTE", "WORD", "DWORD", "LWORD", "SINT", "USINT", "INT", "UINT",
    "DINT", "UDINT", "LINT", "ULINT", "REAL", "LREAL", "TIME", "LTIME",
    "S5TIME", "CHAR", "WCHAR", "DATE", "TOD", "LTOD", "DTL", "STRING", "WSTRING",
}

PERSISTENT = {"VAR", "VAR_STAT", "VAR_OUTPUT", "VAR_IN_OUT"}
SECTIONS_CN = {
    "VAR_INPUT": "输入", "VAR_OUTPUT": "输出", "VAR_IN_OUT": "输入输出",
    "VAR_TEMP": "临时", "VAR_STAT": "静态", "VAR": "静态",
}

STYLE_BLOCK_PREFIXES = {
    "FUNCTION_BLOCK": ("FB_", "LBC_", "LGF_", "LMC_"),
    "FUNCTION": ("FC_", "LBC_", "LGF_", "LMC_"),
    "ORGANIZATION_BLOCK": ("OB_", "Main", "Startup", "Cyclic"),
}
INSTANCE_TYPE_HINTS = ("TON", "TOF", "TP", "TONR", "CTU", "CTD", "CTUD", "R_TRIG", "F_TRIG", "FB_", "LBC_", "LGF_")


def strip_comments(s: str) -> str:
    s = re.sub(r"\(\*.*?\*\)", lambda m: " " * len(m.group(0)), s, flags=re.S)
    s = re.sub(r"//[^\n]*", lambda m: " " * len(m.group(0)), s)
    return s


def split_blocks(src: str):
    out = []
    marks = list(RE_BLOCK.finditer(src))
    for m in marks:
        kind, name = m.group(1).upper(), m.group(2)
        end_re = re.compile(r"\bEND_%s\b" % kind, re.I)
        e = end_re.search(src, m.end())
        body = src[m.end(): e.end() if e else len(src)]
        out.append((kind, name, body))
    return out


def parse_decls(body: str):
    decls = []
    secs = list(RE_SECTION.finditer(body))
    for i, m in enumerate(secs):
        sec = m.group(1).upper()
        stop = body.find("END_VAR", m.end())
        nxt = secs[i + 1].start() if i + 1 < len(secs) else len(body)
        chunk = body[m.end(): min(x for x in (stop if stop >= 0 else len(body), nxt) if x >= 0)]
        for d in RE_DECL.finditer(chunk):
            names = [n.strip() for n in d.group(1).split(",")]
            raw = d.group(2)
            typ = raw.split(":=")[0].strip()
            has_init = ":=" in raw
            for n in names:
                decls.append((sec, n, typ, has_init))
    return decls


def body_of(body: str) -> str:
    m = re.search(r"\bBEGIN\b", body, re.I)
    return body[m.end():] if m else body


def scan_bom(path):
    """含非 ASCII 却缺 UTF-8 BOM：TIA 会按 GBK/ANSI 读，中文变乱码、常报假语法错。"""
    b = path.read_bytes()
    if b[:3] == b"\xef\xbb\xbf":
        return []
    txt = b.decode("utf-8", "replace")
    lines = [i + 1 for i, l in enumerate(txt.splitlines()) if any(ord(c) > 127 for c in l)]
    if not lines:
        return []          # 纯 ASCII，无 BOM 合法
    return [dict(file=path.name, block="-", level="warn", kind="缺 BOM",
                 msg="第 %d 行起含非 ASCII 却没有 UTF-8 BOM（用 utf-8-sig 另存），TIA 会按 GBK 读成乱码" % lines[0])]

def scan_non_ascii(raw: str, fname: str):
    issues = []
    line, col = 1, 0
    i, n = 0, len(raw)
    in_sq = in_dq = in_lc = in_bc = False
    while i < n:
        ch = raw[i]
        nxt = raw[i + 1] if i + 1 < n else ""
        col += 1
        if ch == "\n":
            line += 1
            col = 0
            in_lc = False
            i += 1
            continue
        if in_lc:
            i += 1
            continue
        if in_bc:
            if ch == "*" and nxt == ")":
                in_bc = False
                i += 2
                col += 1
            else:
                i += 1
            continue
        if in_sq:
            if ch == "'":
                in_sq = False
            i += 1
            continue
        if in_dq:
            if ch == '"':
                in_dq = False
            i += 1
            continue
        if ch == "(" and nxt == "*":
            in_bc = True
            i += 2
            col += 1
            continue
        if ch == "/" and nxt == "/":
            in_lc = True
            i += 2
            col += 1
            continue
        if ch == "'":
            in_sq = True
            i += 1
            continue
        if ch == '"':
            in_dq = True
            i += 1
            continue
        if ord(ch) > 127:
            issues.append(dict(
                file=fname, block="-", level="warn", kind="非 ASCII 字符",
                msg="行 %d 列 %d：%r（U+%04X）出现在代码区，建议改 ASCII 等价写法" % (line, col, ch, ord(ch)),
            ))
        i += 1
    return issues


def lint_styleguide(kind: str, name: str, decls, code: str, fname: str):
    """Siemens Programming Styleguide V2.1.0 规范检查（需 --styleguide 开启）。"""
    issues = []

    def add(level, what, msg):
        issues.append(dict(file=fname, block=name, level=level, kind=what, msg=msg))

    allowed = STYLE_BLOCK_PREFIXES.get(kind)
    if allowed and not any(name.startswith(p) for p in allowed):
        add("info", "SG04 块命名前缀", f"块名 `{name}` 未遵循推荐前缀 {allowed}")

    for sec, var, typ, _has_init in decls:
        t_up = typ.upper()
        if sec in ("VAR", "VAR_STAT"):
            is_inst = any(h in t_up for h in INSTANCE_TYPE_HINTS)
            if is_inst and not (var.startswith("inst") or var.startswith("stat")):
                add("info", "SG01 实例前缀", f"静态实例 `#{var}` ({typ}) 建议以 `inst` 或 `stat` 开头（Styleguide V2.1.0）")
            elif not is_inst and not var.startswith("stat"):
                add("info", "SG01 静态变量前缀", f"静态变量 `#{var}` ({typ}) 建议以 `stat` 开头（Styleguide V2.1.0）")
        elif sec == "VAR_TEMP":
            if var != "abTemp" and not var.startswith("temp"):
                add("info", "SG02 临时变量前缀", f"临时变量 `#{var}` ({typ}) 建议以 `temp` 开头（Styleguide V2.1.0）")
        elif sec == "VAR_INPUT":
            if "ARRAY" in t_up or "STRUCT" in t_up or t_up.startswith("UDT_") or t_up.startswith("TYPE"):
                add("warn", "SG05 复杂入参传值", f"`#{var}` ({typ}) 位于 VAR_INPUT，复杂结构建议改为 VAR_IN_OUT 避免按值拷贝")

    if kind in ("FUNCTION_BLOCK", "FUNCTION"):
        for m in re.finditer(r'"(DB_[A-Za-z0-9_]+)"\s*\.', code):
            add("warn", "SG03 块内直访全局DB", f'在 {kind} `{name}` 内直接访问全局 DB `"{m.group(1)}"`，建议通过 VAR_IN_OUT/接口传参以保持块独立性')

    return issues


def lint_text(src: str, fname: str, styleguide: bool = False):
    issues = []

    def add(level, block, what, msg):
        issues.append(dict(file=fname, block=block, level=level, kind=what, msg=msg))

    for kind, name, body in split_blocks(src):
        if kind == "DATA_BLOCK":
            continue
        decls = parse_decls(body)
        code = body_of(body)
        types = {n: t for _s, n, t, _i in decls}
        inited = {n for _s, n, _t, i in decls if i}

        for m in re.finditer(r"/\s*0(?:\.0*)?(?![0-9.])", code):
            add("error", name, "除零", "出现除以字面量 0：`%s`" % code[max(0, m.start() - 12): m.end() + 6].strip())
        for m in re.finditer(r"\bMOD\s+0(?![\d.])", code, re.I):
            add("error", name, "除零", "出现 MOD 0（同样会触发除零）")

        for m in re.finditer(r"#([A-Za-z_]\w*)\s*(<>|<=|>=|=|<|>)", code):
            v, op = m.group(1), m.group(2)
            if op in ("=", "<>") and RE_REAL_TYPES.search(types.get(v, "")):
                add("warn", name, "REAL 等值比较", "#%s 是 %s，用 `%s` 精确比较浮点几乎永远不成立，建议用区间/ABS 容差" % (v, types.get(v), op))

        for m in RE_CASE.finditer(code):
            if not re.search(r"\bELSE\b", m.group(1), re.I):
                add("warn", name, "CASE 缺 ELSE", "CASE 没有 ELSE 分支：没有命中时目标变量保持上一次的值")

        for m in RE_RUNTIME.finditer(code):
            tail = code[m.end(): m.end() + 60]
            depth, buf, i = 1, "", 0
            while i < len(tail) and depth:
                ch = tail[i]
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        break
                buf += ch
                i += 1
            if "MEM" not in buf.upper():
                add("error", name, "RUNTIME 缺 MEM", "`RUNTIME()` 必须带 `MEM := <LReal 变量>`，否则 TIA 报参数不匹配")

        for m in re.finditer(r"#([A-Za-z_]\w*)\s*:=\s*#\1\s*;", code):
            add("warn", name, "自赋值", "`#%s := #%s;` 什么也没做" % (m.group(1), m.group(1)))

        for m in RE_INT_CALL.finditer(code):
            add("info", name, "REAL→整型截断", "%s 直接截断（不是四舍五入），确认这是想要的" % m.group(1).upper())

        for sec, var, typ, _has_init in decls:
            if var.upper() in RESERVED_WORDS:
                add("error", name, "保留字作标识符", "#%s（%s）是 IEC/TIA 保留字，不能用作变量名，请改名" % (var, SECTIONS_CN.get(sec, sec)))

        first = {}
        for m in RE_VAR_USE.finditer(code):
            v = m.group(1)
            if v in first:
                continue
            rest = code[m.end(): m.end() + 12]
            pre = code[max(0, m.start() - 24): m.start()]
            is_write = bool(re.match(r"\s*:=", rest)) or bool(RE_NAMED_ARG.search(pre))
            first[v] = (m.start(), is_write)
        for sec, var, typ, _has_init in decls:
            if sec == "VAR_INPUT":
                continue
            if var not in first:
                if sec == "VAR_TEMP" and "array" in typ.lower():
                    continue
                add("info", name, "未使用变量", "#%s 声明为%s但函数体里没出现" % (var, SECTIONS_CN.get(sec, sec)))
                continue
            _pos, is_write = first[var]
            base = re.match(r"[A-Za-z_]\w*", typ)
            scalar = bool(base) and base.group(0).upper() in SCALAR_TYPES
            if not is_write and sec in PERSISTENT and scalar and var not in inited:
                add("warn", name, "读在写之前", "#%s（%s）第一次出现就是被读，首次扫描可能是 0/不确定值" % (var, SECTIONS_CN.get(sec, sec)))

        for m in re.finditer(r"%(I|Q|M|DB)([WDB]?)([0-9]+)", code, re.I):
            add("error", name, "绝对地址", '出现绝对地址 `%s`：块里必须用符号名（标签表里起名后用 "名字"），绝对地址在换 PLC/改硬件后必错' % m.group(0))

        for m in re.finditer(r"\bTHEN\s*(END_IF|ELSIF|ELSE)\b", code, re.I):
            add("warn", name, "空 IF 分支", "IF 条件成立后什么都没做（THEN 直接跟 %s）" % m.group(1).upper())
        for m in re.finditer(r"\bELSE\s*END_IF\b", code, re.I):
            add("warn", name, "空 ELSE 分支", "ELSE 后面是空的，不如去掉这个 ELSE")

        if styleguide:
            issues.extend(lint_styleguide(kind, name, decls, code, fname))

    return issues


def unused_blocks(file_texts):
    blocks = {}
    for fname, src in file_texts.items():
        for kind, name, _body in split_blocks(src):
            if kind in ("FUNCTION", "FUNCTION_BLOCK"):
                blocks[name] = fname
    found = []
    for name, fname in blocks.items():
        pat = re.compile(r'"%s"|\b%s\s*\(' % (re.escape(name), re.escape(name)), re.I)
        called = False
        for other, src in file_texts.items():
            if other == fname:
                # 同文件内互调也算"被调用"：定义行本身占一次，出现 ≥2 次才是真调用。
                # 原来无条件 continue 跳过本文件 → 同文件里的块全被误报"未被调用"（2026-11-30 修）
                if len(pat.findall(src)) >= 2:
                    called = True
                    break
                continue
            if pat.search(src):
                called = True
                break
        if not called:
            found.append(dict(file=fname, block=name, level="info", kind="未被调用", msg="本目录里没有块调用它（若由外部 OB/HMI 使用可忽略）"))
    return found


def write_junit(path: Path, files: list[Path], all_issues: list[dict]) -> None:
    by_file: dict[str, list[dict]] = {f.name: [] for f in files}
    for it in all_issues:
        by_file.setdefault(it["file"], []).append(it)
    errs_total = sum(1 for f_its in by_file.values() if any(i["level"] == "error" for i in f_its))
    suite = ET.Element("testsuite", name="scl_lint", tests=str(len(files)), failures=str(errs_total))
    for f in files:
        tc = ET.SubElement(suite, "testcase", classname="scl_lint", name=f.name)
        its = by_file.get(f.name, [])
        errs = [i for i in its if i["level"] == "error"]
        warns = [i for i in its if i["level"] == "warn"]
        if errs:
            fail = ET.SubElement(tc, "failure", message=f"{len(errs)} error(s)")
            fail.text = "\n".join(f"[{i['level']}] {i['block']} {i['kind']}: {i['msg']}" for i in errs)
        if warns:
            so = ET.SubElement(tc, "system-out")
            so.text = "\n".join(f"[{i['level']}] {i['block']} {i['kind']}: {i['msg']}" for i in warns)
    path.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(suite).write(path, encoding="utf-8", xml_declaration=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--styleguide", action="store_true", help="开启西门子 Programming Styleguide V2.1.0 规范检查")
    ap.add_argument("--junit", default="", help="输出 JUnit XML 报告路径（CI 集成用）")
    ap.add_argument("--no-unused", action="store_true", help='不检查"未调用块"（多目录拼装时用）')
    args = ap.parse_args()

    files: list[Path] = []
    for p in args.paths:
        q = Path(p)
        if q.is_dir():
            files.extend(sorted(q.glob("*.scl")))
        elif q.exists():
            files.append(q)
        else:
            sys.exit(f"找不到：{p}")

    all_issues = []
    texts = {}
    for f in files:
        raw = f.read_text(encoding="utf-8-sig", errors="replace")
        all_issues.extend(scan_bom(f))
        all_issues.extend(scan_non_ascii(raw, f.name))
        src = strip_comments(raw)
        texts[f.name] = src
        all_issues.extend(lint_text(src, f.name, styleguide=args.styleguide))
    if len(files) > 1 and not args.no_unused:
        all_issues.extend(unused_blocks(texts))

    if args.junit:
        write_junit(Path(args.junit), files, all_issues)

    if args.json:
        print(json.dumps(all_issues, ensure_ascii=False, indent=2))
    else:
        cur = None
        for it in all_issues:
            if it["file"] != cur:
                cur = it["file"]
                print(f"\n== {cur} ==")
            print(f"  [{it['level']}] {it['block']} {it['kind']}：{it['msg']}")
        n_err = sum(1 for i in all_issues if i["level"] == "error")
        n_warn = sum(1 for i in all_issues if i["level"] == "warn")
        n_info = sum(1 for i in all_issues if i["level"] == "info")
        print(f"\n{len(files)} 个文件：error {n_err} / warn {n_warn} / info {n_info}")
    return 1 if any(i["level"] == "error" for i in all_issues) else 0


if __name__ == "__main__":
    sys.exit(main())
