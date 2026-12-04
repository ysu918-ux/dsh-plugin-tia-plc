# -*- coding: utf-8 -*-
"""变量写点分析 —— 回答"这个变量是谁写的、写了几处、有没有人读"。

查的是编译器不管的那类问题：
  · 同一个变量有多个写点 → 谁最后写谁赢，逻辑上多半是错
  · 只读没人写           → 值永远是 0/初值（就像 rActX 卡在 99.96 那次）
  · 只写没人读           → 死变量，通常是被漏掉的输出

用法：
  python write_points.py <文件或目录> [--var rActX] [--block FB_AxisGroupSim]
                         [--json] [--quiet]
只读静态分析，不连 TIA、不改任何东西。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from scl_lint import body_of, parse_decls, split_blocks, strip_comments  # noqa: E402

RE_WRITE = re.compile(r"#([A-Za-z_]\w*)\s*:=")
RE_READ = re.compile(r"#([A-Za-z_]\w*)")
RE_DB = re.compile(r'"([A-Za-z_][\w]*)"\s*\.\s*([A-Za-z_]\w*)')
RE_NAMED_ARG = re.compile(r"[A-Za-z_]\w*\s*:=\s*$")

SCALAR = {"BOOL","BYTE","WORD","DWORD","LWORD","SINT","USINT","INT","UINT","DINT",
          "UDINT","LINT","ULINT","REAL","LREAL","TIME","LTIME","S5TIME","CHAR","WCHAR"}
OPEN_KW = re.compile(r"\b(IF|CASE|FOR|WHILE|REPEAT)\b", re.I)
CLOSE_KW = re.compile(r"\b(END_IF|END_CASE|END_FOR|END_WHILE|END_REPEAT)\b", re.I)
BRANCH_KW = re.compile(r"\b(ELSIF|ELSE)\b|^\s*\d+(?:\s*,\s*\d+)*\s*:", re.I)
# 结构体开/闭配对：原来 pop 不看类型，END_IF 能弹掉 FOR 帧；同一行 "END_IF … IF …"
# 又会先弹外层再压内层，整条路径错位（2026-11-30 修）。改成按出现顺序、按类型配对。
_PAIR = {"END_IF": "IF", "END_CASE": "CASE", "END_FOR": "FOR",
         "END_WHILE": "WHILE", "END_REPEAT": "REPEAT"}
ANY_KW = re.compile(r"\b(END_IF|END_CASE|END_FOR|END_WHILE|END_REPEAT|IF|CASE|FOR|WHILE|REPEAT|ELSIF|ELSE)\b", re.I)


def path_signatures(lines):
    """给每行算一个"分支路径签名"：同一路径上写两次才是可疑，不同分支各写一次是正常的。"""
    frames = []      # [kind, branch_id, 构造体唯一编号]
    sigs = []
    counter = 0
    for line in lines:
        for m in ANY_KW.finditer(line):
            kw = m.group(1).upper()
            if kw.startswith("END_"):
                want = _PAIR[kw]
                for i in range(len(frames) - 1, -1, -1):
                    if frames[i][0] == want:
                        del frames[i]
                        break
            elif kw in ("ELSIF", "ELSE"):
                if frames:
                    frames[-1][1] += 1
            else:
                counter += 1
                frames.append([kw, 0, counter])
        # CASE 的数值标签单独算一条分支
        if re.match(r"^\s*\d+(?:\s*,\s*\d+)*\s*:", line) and frames:
            frames[-1][1] += 1
        # 编号要进签名，否则两个平级的 IF 会被当成同一条路径
        sigs.append(tuple((k, cid, b) for k, b, cid in frames))
    return sigs


def scan(text: str, fname: str):
    """返回 (per_var, db_writes, db_reads)。

    per_var[block][var] = {"writes":[(line,code)], "reads":[(line,code)], "decl":(sec,type)}
    """
    per_var = {}
    db_w = {}
    db_r = {}
    _cursor = 0          # 顺序扫描游标：两个块体完全相同时 text.index() 会都指到第一个（2026-11-30 修）
    for kind, name, body in split_blocks(text):
        if kind == "DATA_BLOCK":
            # DB 里的成员声明也登记一下，方便"只读未写"判断
            decls = parse_decls(body)
            per_var.setdefault(name, {})
            for sec, var, typ, _i in decls:
                per_var[name].setdefault(var, {"writes": [], "reads": [],
                                               "decl": (sec, typ), "db": True})
            continue
        decls = parse_decls(body)
        code = body_of(body)
        # 行号：body 起始在原文中的行偏移（按游标顺序找，重复块体才不会都算到第一处）
        _pos = text.find(body, _cursor)
        if _pos < 0:
            _pos = text.index(body)
        _cursor = _pos + len(body)
        start_line = text[: _pos + (body.index(code) if code in body else 0)].count("\n") + 1
        lines = code.splitlines()
        info = per_var.setdefault(name, {})
        for sec, var, typ, _i in decls:
            info.setdefault(var, {"writes": [], "reads": [], "decl": (sec, typ)})

        sigs = path_signatures(lines)
        for i, line in enumerate(lines):
            ln = start_line + i
            for m in RE_WRITE.finditer(line):
                v = m.group(1)
                info.setdefault(v, {"writes": [], "reads": [], "decl": (None, None)})
                info[v]["writes"].append((ln, line.strip(), sigs[i]))
            for m in RE_READ.finditer(line):
                v = m.group(1)
                rest = line[m.end(): m.end() + 4]
                pre = line[max(0, m.start() - 20): m.start()]
                if re.match(r"\s*:=", rest):
                    continue                      # 左边是赋值，不算读
                # 作为命名参数传给调用（`Pin := #x`）是**读**：值被消费掉了
                info.setdefault(v, {"writes": [], "reads": [], "decl": (None, None)})
                info[v]["reads"].append((ln, line.strip()))
            # RUNTIME 的 MEM 是 InOut：传进去等于被写
            for m in re.finditer(r"\bMEM\s*:=\s*#([A-Za-z_]\w*)", line):
                v = m.group(1)
                info.setdefault(v, {"writes": [], "reads": [], "decl": (None, None)})
                info[v]["writes"].append((ln, line.strip(), sigs[i]))
            for m in RE_DB.finditer(line):
                db, mem = m.group(1), m.group(2)
                key = f'{db}.{mem}'
                tail = line[m.end(): m.end() + 6]
                if re.match(r"\s*:=", tail):
                    db_w.setdefault(key, []).append((fname, ln, line.strip()))
                else:
                    db_r.setdefault(key, []).append((fname, ln, line.strip()))
    return per_var, db_w, db_r


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--var", default="")
    ap.add_argument("--block", default="")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--quiet", action="store_true", help="只看可疑项")
    args = ap.parse_args()

    files = []
    for p in args.paths:
        q = Path(p)
        if q.is_dir():
            files.extend(sorted(q.glob("*.scl")))
        elif q.exists():
            files.append(q)
    if not files:
        sys.exit("没有找到 .scl")

    all_var, all_dw, all_dr = {}, {}, {}
    for f in files:
        text = strip_comments(f.read_text(encoding="utf-8-sig", errors="replace"))
        pv, dw, dr = scan(text, f.name)
        for b, vs in pv.items():
            all_var.setdefault(b, {})
            for v, d in vs.items():
                tgt = all_var[b].setdefault(v, {"writes": [], "reads": [], "decl": d.get("decl")})
                tgt["writes"].extend(d["writes"])
                tgt["reads"].extend(d["reads"])
                if d.get("decl"):
                    tgt["decl"] = d["decl"]
        for k, v in dw.items():
            all_dw.setdefault(k, []).extend(v)
        for k, v in dr.items():
            all_dr.setdefault(k, []).extend(v)

    multi, never_written, never_read = [], [], []
    for b, vs in all_var.items():
        for v, d in vs.items():
            if args.block and b != args.block:
                continue
            if args.var and args.var.lower() not in v.lower():
                continue
            sigs_of = {}
            for w in d["writes"]:
                sig = w[2] if len(w) > 2 else ()
                sigs_of.setdefault(sig, []).append(w)
            same_path_twice = any(len(ws) > 1 for ws in sigs_of.values())
            if same_path_twice:
                multi.append((b, v, d))
            sec, typ = d["decl"] if d["decl"] else (None, None)
            scalar = bool(typ) and re.match(r"[A-Za-z_]\w*", typ) and \
                re.match(r"[A-Za-z_]\w*", typ).group(0).upper() in SCALAR
            if not d["writes"] and d["reads"] and sec in ("VAR", "VAR_STAT", "VAR_OUTPUT") and scalar:
                never_written.append((b, v, d))
            if d["writes"] and not d["reads"] and sec in ("VAR", "VAR_STAT", "VAR_TEMP"):
                never_read.append((b, v, d))

    if args.json:
        out = {
            "multi_writer": [{"block": b, "var": v, "writes": d["writes"]} for b, v, d in multi],
            "never_written": [{"block": b, "var": v, "reads": d["reads"][:5]} for b, v, d in never_written],
            "never_read": [{"block": b, "var": v, "writes": d["writes"][:5]} for b, v, d in never_read],
            "db_multi_writer": {k: v for k, v in all_dw.items() if len(v) > 1},
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    if not args.quiet:
        print("== 写点/读点（按块）==")
        for b in sorted(all_var):
            if args.block and b != args.block:
                continue
            for v in sorted(all_var[b]):
                if args.var and args.var.lower() not in v.lower():
                    continue
                d = all_var[b][v]
                if not d["writes"] and not d["reads"]:
                    continue
                wtxt = ", ".join(f"L{w[0]}" for w in d["writes"]) or "—"
                rtxt = ", ".join(f"L{r[0]}" for r in d["reads"]) or "—"
                print(f"  {b}.{v:<22} 写 {len(d['writes']):>2} 处 [{wtxt}]   "
                      f"读 {len(d['reads']):>2} 处 [{rtxt}]")

    if all_dw or all_dr:
        print("\n== 跨块 DB 成员 ==")
        for k in sorted(set(all_dw) | set(all_dr)):
            w = all_dw.get(k, [])
            r = all_dr.get(k, [])
            print(f"  {k:<28} 写 {len(w)} 处  读 {len(r)} 处"
                  + ("   ← 多写点" if len(w) > 1 else ""))

    print("\n== 可疑项 ==")
    if multi:
        print(f"  多写点（{len(multi)} 个）—— 谁最后写谁赢，确认是有意的：")
        for b, v, d in multi:
            print(f"    {b}.{v}")
            for w in d["writes"]:
                print(f"      L{w[0]}: {w[1][:90]}")
    if never_written:
        print(f"  只读没人写（{len(never_written)} 个）—— 值是 0/初值，确认是不是漏了：")
        for b, v, d in never_written[:12]:
            print(f"    {b}.{v}（{d['decl'][1] if d['decl'] else '?'}）")
    if never_read:
        print(f"  只写没人读（{len(never_read)} 个）—— 死变量：")
        for b, v, d in never_read[:12]:
            print(f"    {b}.{v}（{d['decl'][1] if d['decl'] else '?'}）")
    if not (multi or never_written or never_read):
        print("  没有可疑项")
    return 0


if __name__ == "__main__":
    sys.exit(main())
