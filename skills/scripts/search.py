# -*- coding: utf-8 -*-
"""检索本机 TIA Portal 帮助全文索引（build_index.py 生成的 SQLite FTS5）。

用法：
  python search.py "保持型定时器"
  python search.py "PROFINET 设备名" --limit 5 --book Basics
  python search.py "SCL FOR 循环" --json
  python search.py "trace configuration"            # 纯英文 → 查 en-US 库
  python search.py "运动控制 仿真轴" --lang both     # 中英两库合并
  python search.py "trace" --lang en --read 1       # 读英文整页正文

输出：命中页标题、所属帮助书、原文 snippets、以及 zip 内页路径。
中文显示时会去掉入库时为分词加的 CJK 空格。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys

from build_index import CJK, DEFAULT_DB, HELP_ROOT, html_to_text, seg

HERE = os.path.dirname(os.path.abspath(__file__))
PUNCT = "，。、；：！？（）【】《》“”‘’…—·「」『』"
RE_CJK_GAP = re.compile(f"(?<=[{CJK}{PUNCT}]) (?=[{CJK}{PUNCT}])")
RE_ANY_WS = re.compile(r"\s+")
RE_SPACE = re.compile(r"[ \t]+")


def unseg(s: str) -> str:
    return RE_CJK_GAP.sub("", s)


EN_DB = os.path.join(os.path.dirname(DEFAULT_DB), "tia_help_en.db")
DB_BY_LANG = {"zh": DEFAULT_DB, "en": EN_DB}
LANG_NAME = {"zh": "zh-CN", "en": "en-US"}


def pick_langs(mode: str, query: str) -> list[str]:
    """auto：查询里有中文就查中文库，纯英文就查英文库（英文库没建时回退中文）。"""
    if mode == "zh":
        return ["zh"]
    if mode == "en":
        return ["en"]
    if mode == "both":
        return ["zh", "en"]
    has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in query)
    if has_cjk:
        return ["zh"]
    return ["en"] if os.path.exists(EN_DB) else ["zh"]


def read_page(book: str, path: str, lang: str = "zh-CN") -> tuple[str, str]:
    """从帮助 zip 里取出一页全文。"""
    import zipfile

    zp = os.path.join(HELP_ROOT, lang, book + ".zip")
    with zipfile.ZipFile(zp) as z:
        names = set(z.namelist())
        cand = path
        if cand not in names:
            # 索引里存的是 zh-CN/<书>/<...>，压缩包内是 <...>
            prefix = "%s/%s/" % (lang, book)
            if path.startswith(prefix):
                cand = path[len(prefix):]
        if cand not in names:
            raise SystemExit("压缩包里找不到该页：%s" % path)
        data = z.read(cand)
    return html_to_text(data)


def build_match(query: str) -> str:
    parts = [p for p in query.split() if p]
    if not parts:
        return ""
    phrases = []
    for p in parts:
        toks = seg(p).split()
        if not toks:
            continue
        phrases.append('"' + " ".join(toks) + '"')
    return " AND ".join(phrases)


def highlight(snippet: str) -> str:
    s = unseg(snippet.replace("\n", " "))
    return RE_ANY_WS.sub(" ", s).strip()


def search(db: str, query: str, limit: int, book: str | None):
    if not os.path.exists(db):
        sys.exit(f"索引不存在：{db}（先跑 build_index.py）")
    m = build_match(query)
    if not m:
        sys.exit("查询为空")
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    sql = (
        "SELECT book, path, title, "
        "snippet(docs, 3, '【', '】', ' … ', 24) AS snip, bm25(docs) AS score "
        "FROM docs WHERE docs MATCH ?"
    )
    args: list = [m]
    if book:
        sql += " AND book LIKE ?"
        args.append(f"%{book}%")
    sql += " ORDER BY score LIMIT ?"
    args.append(limit)
    rows = con.execute(sql, args).fetchall()
    con.close()
    return [
        {
            "book": r[0],
            "path": r[1],
            "title": unseg(r[2] or "").strip(),
            "snippet": highlight(r[3] or ""),
            "score": round(r[4], 3),
        }
        for r in rows
    ]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("query", nargs="+", help="检索词，可多个（AND）")
    ap.add_argument("--db", default=None, help="只查指定库（默认按 --lang 选库）")
    ap.add_argument("--lang", default="auto", choices=["auto", "zh", "en", "both"],
                    help="auto=CJK 查询查中文库、纯英文查询查英文库；both=两库合并")
    ap.add_argument("--limit", type=int, default=8)
    ap.add_argument("--book", default=None, help="按帮助书名过滤，如 Basics / S7 / WinCC")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--read", type=int, default=None, metavar="N",
                    help="打印第 N 条命中的整页正文")
    args = ap.parse_args()

    q = " ".join(args.query)
    langs = pick_langs(args.lang, q) if not args.db else ["zh"]
    pairs = [("zh-CN", DEFAULT_DB)] if args.db else [(LANG_NAME[l], DB_BY_LANG[l]) for l in langs]
    rows: list[dict] = []
    for lang_tag, db in pairs:
        if not os.path.exists(db):
            if args.db:
                sys.exit(f"索引不存在：{db}（先跑 build_index.py）")
            continue  # 另一种语言没建索引就先跳过
        got = search(db, q, args.limit if len(pairs) == 1 else args.limit, args.book)
        for r in got:
            r["lang"] = lang_tag
        rows.extend(got)
    if len(pairs) > 1:
        rows.sort(key=lambda r: r["score"])
        rows = rows[: args.limit]
    if not rows and not args.db and not any(os.path.exists(d) for _, d in pairs):
        sys.exit("索引不存在：先跑 build_index.py")

    if args.read:
        if not rows or args.read > len(rows):
            sys.exit(f"没有第 {args.read} 条命中")
        r = rows[args.read - 1]
        lang = r.get("lang", "zh-CN")
        title, body = read_page(r["book"], r["path"], lang)
        print(f"# {unseg(title or r['title'])}")
        print(f"# 书: {r['book']}  页: {r['path']}\n")
        lines = [unseg(RE_SPACE.sub(" ", ln)).strip() for ln in body.splitlines()]
        print("\n".join(ln for ln in lines if ln))
        return 0
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    if not rows:
        print(f"没有命中：{q}")
        return 2
    tag = "，中英合并" if len(pairs) > 1 else ""
    print(f"命中 {len(rows)} 条（{q}{tag}）\n")
    for i, r in enumerate(rows, 1):
        lang = f" [{r.get('lang', 'zh-CN')}]" if len(pairs) > 1 else ""
        print(f"[{i}] {r['title'] or '(无标题)'}{lang}")
        print(f"    书: {r['book']}")
        print(f"    {r['snippet']}")
        print(f"    页: {r['path']}")
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
