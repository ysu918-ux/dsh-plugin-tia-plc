# -*- coding: utf-8 -*-
"""查"自有语料"索引：我们以前怎么写的（块级、可直接当范本）。

配套 build_self_index.py。和官方帮助检索（tools/docsearch/search.py）分工：
  · 官方帮助 = 指令/参数/语法的权威答案（"这个块有几个参数"）
  · 自有语料 = 本机写过、能编译的成品（"我们上一次是怎么摆梯级的"）

用法：
  python search_self.py 步序 调度                      # 中文检索
  python search_self.py 伺服 定位 --kind s7dcl          # 只查代码块
  python search_self.py 三值 --kind md --limit 3        # 只查经验笔记
  python search_self.py 轴组 --read 1                   # 读第 1 名的完整块
  python search_self.py 步序 --json                     # 机读（给 prompt 拼装用）
"""
from __future__ import annotations

import argparse
import re
import sqlite3
import sys
from pathlib import Path

def _bridge_root(start: Path) -> Path:
    """向上找同时含 tools/ 与 work/ 的那层 = bridge 工作区。"""
    for up in [start] + list(start.parents):
        if (up / "tools").is_dir() and (up / "work").is_dir():
            return up
    return start


DB = _bridge_root(Path(__file__).resolve().parent) / "work" / "tia_self.db"

CJK = r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
RE_CJK = re.compile(f"([{CJK}])")
RE_WS = re.compile(r"[ \t\r\f\v]+")
RE_ANY_WS = re.compile(r"\s+")


def seg(text: str) -> str:
    out = []
    for chunk in re.split(f"([{CJK}]+)", text):
        if not chunk:
            continue
        if re.fullmatch(f"[{CJK}]+", chunk):
            out.append(" ".join(chunk))
        else:
            out.append(RE_WS.sub(" ", chunk))
    return " ".join(x for x in out if x).strip()


def unseg(s: str) -> str:
    return re.sub(f"(?<=[{CJK}]) (?=[{CJK}])", "", s)


PUNCT = r"，。、；：！？（）【】《》""''「」…—～·（）"


def tidy(s: str) -> str:
    """seg 把每个汉字都切开了，展示前把标点两侧的空格去掉（纯观感）。"""
    s = unseg(RE_ANY_WS.sub(" ", s)).strip()
    for _ in range(2):
        s = re.sub(rf"\s+([{PUNCT}])", r"\1", s)
        s = re.sub(rf"([{PUNCT}])\s+", r"\1", s)
    s = re.sub(r'"\s+', '"', s)
    s = re.sub(r'\s+"', '"', s)
    return s.strip()


def build_match(query: str) -> str:
    phrases = []
    for p in query.split():
        toks = seg(p).split()
        if toks:
            phrases.append('"' + " ".join(toks) + '"')
    return " AND ".join(phrases)


def search(db: Path, query: str, limit: int, kind: str, name: str, path: str):
    if not db.exists():
        sys.exit(f"索引不存在：{db}（先跑 build_self_index.py）")
    m = build_match(query)
    if not m:
        sys.exit("查询为空")
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    sql = (
        "SELECT b.id, b.kind, b.lang, b.path, b.name, b.line, "
        "snippet(fts, 1, '【', '】', ' … ', 28) AS snip, bm25(fts) AS score "
        "FROM fts JOIN blocks b ON b.id = fts.rowid WHERE fts MATCH ?"
    )
    args: list = [m]
    if kind != "all":
        sql += " AND b.kind = ?"
        args.append(kind)
    if name:
        sql += " AND b.name REGEXP ?"
        con.create_function("REGEXP", 2, lambda pat, val: 1 if re.search(pat, val or "") else 0)
        args.append(name)
    if path:
        sql += " AND b.path LIKE ?"
        args.append(f"%{path}%")
    # 先看相关度，再把"有 RUNG 的完整块"往前抬：接口残片（X_fix1 那种）不能压过成品
    sql += " ORDER BY score + 0.6 * (3 - b.quality) LIMIT ?"
    args.append(limit)
    rows = con.execute(sql, args).fetchall()
    con.close()
    return [
        {
            "id": r[0], "kind": r[1], "lang": r[2], "path": r[3],
            "name": r[4], "line": r[5],
            "snippet": tidy(r[6] or ""),
            "score": round(r[7], 4),
        }
        for r in rows
    ]


def read_block(db: Path, bid: int) -> str:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    r = con.execute("SELECT path, name, line, text FROM blocks WHERE id=?", (bid,)).fetchone()
    con.close()
    if not r:
        return ""
    return f"# {r[1]}  ({r[0]}:{r[2]})\n{r[3]}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="检索自有语料（我们以前怎么写的）")
    ap.add_argument("query", nargs="+", help="检索词，多个 = AND")
    ap.add_argument("--db", default=str(DB))
    ap.add_argument("--kind", default="all", choices=["all", "s7dcl", "scl", "md"])
    ap.add_argument("--limit", type=int, default=5)
    ap.add_argument("--name", default=None, help="块名正则，如 '^FB_'")
    ap.add_argument("--path", default=None, help="路径包含")
    ap.add_argument("--read", type=int, default=None, metavar="N", help="打印第 N 名的完整内容")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    db = Path(args.db)
    q = " ".join(args.query)
    hits = search(db, q, args.limit, args.kind, args.name, args.path)
    if args.json:
        import json
        print(json.dumps(hits, ensure_ascii=False, indent=2))
        return 0 if hits else 1
    if not hits:
        print(f"没有命中：{q}")
        return 1
    for i, h in enumerate(hits, 1):
        print(f"[{i}] {h['name']}  ({h['kind']}/{h['lang']})  {h['path']}:{h['line']}")
        print(f"    {h['snippet']}")
    if args.read:
        n = args.read
        if not 1 <= n <= len(hits):
            print(f"\n--read 超出范围（1..{len(hits)}）", file=sys.stderr)
            return 2
        print("\n" + "-" * 70)
        print(read_block(db, hits[n - 1]["id"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
