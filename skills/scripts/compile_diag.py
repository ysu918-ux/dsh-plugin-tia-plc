# -*- coding: utf-8 -*-
"""编译诊断 → 结构化根因 + 修复 prompt + 轮次账本。

为什么要有这一步：TIA 的编译消息是一大坨平铺文本（同一根因在多个块里重复几十条），
直接回喂给模型只会让它按最后一条无关消息去改。这个脚本做三件事：
  1. 把消息归并成"根因"（按归一化后的消息文本去重，计数 + 首次出现位置）；
  2. 每条根因配一条可执行提示（本机 33 篇实战记录里踩过的坑优先）；
  3. 追加一行到账本 CSV，让"第几轮、改了什么、还剩几条"可追溯，避免无限重试。

用法：
  python diag.py --json compile_result.json          # 从 MCP CompileAndDiagnosePlc 的返回里读
  python diag.py --text compile.log                  # 从 TIA 消息窗口复制的纯文本读
  python diag.py --demo                              # 用内置样本自检
选项：
  --round N        第几轮（写进账本）
  --ledger PATH    账本位置，默认 work/ledger.csv
  --no-ledger      不写账本
  --json-out       输出机读 JSON（给 prompt 拼装）
退出码：0 = 没有 error；1 = 有 error；2 = 输入不可用
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
from pathlib import Path

def _bridge_root(start: Path) -> Path:
    """向上找同时含 tools/ 与 work/ 的那层（= bridge 工作区）；找不到就用脚本目录。"""
    for up in [start] + list(start.parents):
        if (up / "tools").is_dir() and (up / "work").is_dir():
            return up
    return start


LEDGER = _bridge_root(Path(__file__).resolve().parent) / "work" / "ledger.csv"

# ---------------- 根因知识库：按关键字匹配，给出"该往哪儿看"
HINTS: list[tuple[str, str]] = [
    (r"not compatible|incompatible|不兼容|类型不匹配",
     "类型不匹配：核对引脚数据类型（Bool/Int/Real/LReal/Time/DInt），实参与形参逐个对齐；"
     "注意 S7-1500 的 Time 与 DInt 不能互传。"),
    (r"is not defined|未定义|does not exist|unknown",
     "符号不存在：多半是标签名写错或漏了引号（LAD 里块名/变量名必须双引号），"
     "也可能是 .s7res 没跟着导进去。"),
    (r"address|地址|absolute|DBX|M\d+\.\d",
     "地址/偏移问题：块号重复会导致 ambiguous address —— 检查是否有两个块用了同一个 S7_BlockNumber。"),
    (r"instance data block|背景数据块|instance DB",
     "背景 DB 冲突：FB 改了接口后，旧背景 DB 不兼容，需要重新生成背景 DB 或改回接口。"),
    (r"know-how|protected|UMAC|F 块|fail-safe",
     "保护块：这是 know-how 保护/UMAC/F 块，写前闸会拦，别硬改，改走复制块的路线。"),
    (r"missing|缺少|not found|找不到",
     "缺少依赖：被调块/UDT/技术对象不存在，先建依赖再编译。"),
    (r"syntax|语法|unexpected|invalid",
     "语法错误：回看这一行的 LAD/SCL 写法，SCL 常见是缺分号、END_IF 没配对。"),
]
RE_DEFAULT_HINT = "先看这一条对应的块，把块导出来（vci_export.py --sd）人眼过一遍再改，别凭猜改第二处。"

RE_LINE = re.compile(
    r"(?P<sev>Error|Warning|Information|错误|警告|信息)\s*[:：]?\s*(?P<msg>.+?)(?:\s*\((?P<where>[^()]*)\))?$",
    re.I,
)
RE_PATH = re.compile(r"Path\s*[:：]\s*(?P<p>.+)$", re.I)
RE_NUM = re.compile(r"\b(?:SE)?\d{5,}\b")


def norm_msg(m: str) -> str:
    """把"具体到块/行"的部分抹掉，只留骨架，用来归并同一根因。"""
    m = m.strip()
    m = re.sub(r"\"[^\"]*\"", '"<名>"', m)
    m = RE_NUM.sub("<号>", m)
    m = re.sub(r"\s+", " ", m)
    return m


def hint_for(msg: str) -> str:
    for pat, h in HINTS:
        if re.search(pat, msg, re.I):
            return h
    return RE_DEFAULT_HINT


def walk_json(obj, out: list[dict]) -> None:
    """CompileAndDiagnosePlc 的返回结构随版本变化，这里只认字段名，不认层级。"""
    if isinstance(obj, dict):
        msg = None
        for k in ("Description", "description", "Message", "message", "Msg", "Text"):
            if isinstance(obj.get(k), str) and obj[k].strip():
                msg = obj[k]
                break
        sev = None
        for k in ("Severity", "severity", "Level", "level", "Kind"):
            if isinstance(obj.get(k), str):
                sev = obj[k]
                break
        path = None
        for k in ("Path", "path", "Block", "block", "Object"):
            if isinstance(obj.get(k), str):
                path = obj[k]
                break
        line = None
        for k in ("Line", "line", "LineNumber"):
            if isinstance(obj.get(k), (int, str)):
                line = obj[k]
                break
        if msg:
            out.append({"sev": (sev or "").lower(), "msg": msg.strip(),
                        "where": (path or "").strip(), "line": line})
        for v in obj.values():
            walk_json(v, out)
    elif isinstance(obj, list):
        for v in obj:
            walk_json(v, out)


def parse_text(text: str) -> list[dict]:
    out: list[dict] = []
    cur_where = ""
    for raw in text.splitlines():
        s = raw.strip()
        if not s:
            continue
        mp = RE_PATH.match(s)
        if mp:
            cur_where = mp.group("p").strip()
            continue
        m = RE_LINE.match(s)
        if not m:
            continue
        sev = m.group("sev").lower()
        sev = {"error": "error", "warning": "warning", "information": "info",
               "错误": "error", "警告": "warning", "信息": "info"}.get(sev, sev)
        out.append({"sev": sev, "msg": m.group("msg").strip(),
                    "where": (m.group("where") or cur_where).strip(), "line": None})
    return out


def group(msgs: list[dict]) -> list[dict]:
    errs = [m for m in msgs if m["sev"] in ("error", "errors", "fatal", "critical") or m["sev"].startswith("err")]
    warns = [m for m in msgs if m["sev"].startswith("warn")]
    groups: dict[str, dict] = {}
    for m in errs:
        k = norm_msg(m["msg"])
        g = groups.setdefault(k, {"msg": m["msg"], "count": 0, "wheres": [], "hint": hint_for(m["msg"])})
        g["count"] += 1
        if m["where"] and m["where"] not in g["wheres"]:
            g["wheres"].append(m["where"])
    items = sorted(groups.values(), key=lambda g: -g["count"])
    return {"errors": items, "warn_count": len(warns), "err_count": len(errs),
            "warn_samples": [w["msg"] for w in warns[:5]]}


def write_ledger(round_no: int, res: dict, ledger: Path) -> None:
    ledger.parent.mkdir(parents=True, exist_ok=True)
    new = not ledger.exists()
    with ledger.open("a", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["时间", "轮次", "error", "warning", "根因数", "头号根因"])
        top = res["errors"][0]["msg"][:80] if res["errors"] else ""
        w.writerow([time.strftime("%Y-%m-%d %H:%M:%S"), round_no,
                    res["err_count"], res["warn_count"], len(res["errors"]), top])


def demo() -> int:
    sample = """Error: The data type of the parameter "in1" is not compatible with the data type of the tag (FB_Step / Network 3)
Path: PLC_1/Program blocks/FB_Step
Error: The data type of the parameter "in2" is not compatible with the data type of the tag (FB_Step / Network 3)
Warning: Block number 12 is used more than once (FB_Step)
Error: The tag "启动轴" is not defined (OB_Main / Network 1)
Error: The tag "启动轴" is not defined (OB_Main / Network 4)
"""
    msgs = parse_text(sample)
    res = group(msgs)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    ok = (res["err_count"] == 4 and len(res["errors"]) == 2 and res["warn_count"] == 1)
    print(f"\n自检：{'PASS' if ok else 'FAIL'}（4 条 error 归并成 2 个根因，3+1 条症状）")
    return 0 if ok else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="编译诊断 → 根因 + 修复提示 + 账本")
    ap.add_argument("--json", dest="jsonpath")
    ap.add_argument("--text", dest="textpath")
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--round", type=int, default=1)
    ap.add_argument("--ledger", default=str(LEDGER))
    ap.add_argument("--no-ledger", action="store_true")
    ap.add_argument("--json-out", action="store_true", help="以 JSON 输出（供 prompt 拼装）")
    args = ap.parse_args(argv)

    if args.demo:
        return demo()
    if args.jsonpath:
        msgs: list[dict] = []
        walk_json(json.loads(Path(args.jsonpath).read_text(encoding="utf-8-sig")), msgs)
    elif args.textpath:
        msgs = parse_text(Path(args.textpath).read_text(encoding="utf-8-sig", errors="replace"))
    else:
        msgs = parse_text(sys.stdin.read())
    if not msgs:
        print("没有解析到任何编译消息（检查输入来源）", file=sys.stderr)
        return 2

    res = group(msgs)
    if not args.no_ledger:
        write_ledger(args.round, res, Path(args.ledger))

    if args.json_out:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"error {res['err_count']} 条 → 归并为 {len(res['errors'])} 个根因；"
              f"warning {res['warn_count']} 条\n")
        for i, g in enumerate(res["errors"], 1):
            print(f"[{i}] x{g['count']}  {g['msg'][:120]}")
            if g["wheres"]:
                print(f"      位置：{'; '.join(g['wheres'][:4])}")
            print(f"      对策：{g['hint']}")
        if res["warn_samples"]:
            print("\nwarning 样例：")
            for w in res["warn_samples"]:
                print(f"  - {w[:100]}")
    return 0 if res["err_count"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
