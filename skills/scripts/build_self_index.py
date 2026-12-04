# -*- coding: utf-8 -*-
"""建"自有语料"检索索引（SQLite FTS5）。

和 tools/docsearch 的区别：那个索引装的是西门子官方帮助（"书里怎么写的"），
这个索引装的是**本机自己的东西**（"我们以前是怎么写的"）：
  - 191 个 .s7dcl（导出的 LAD/SD 文本）
  - 45 个 .scl
  - v5\\补充、tia-plc 技能、tools/README、交付\\skill_review 下的经验 md

几处刻意的设计：
  1. 按**块**切片，不按文件切。检索出来就是一个能直接编译的单位，
     才能当生成 prompt 的 few-shot 例子。
  2. 过不了 s7dcl_lint 的块不入库（带 error 的历史坏件不配当范本）。
     跳过项会打印出来，免得悄悄丢语料。
  3. 同名+同内容的副本（work 下 src_half/src_one/src_one2 那种拷贝）只留一份。
  4. 中文按字切分（沿用 docsearch 的 seg），查询时同样处理 + 短语匹配。

用法：
  python build_self_index.py              # 建/更新
  python build_self_index.py --rebuild    # 删库重建
  python build_self_index.py --stats      # 只看统计
"""
from __future__ import annotations

import argparse
import hashlib
import re
import sqlite3
import sys
import time
from pathlib import Path

def _env(name: str) -> str | None:
    """先读进程环境，再读注册表（setx 对已在跑的宿主不即时生效）。"""
    import os
    v = os.environ.get(name)
    if v:
        return v
    if os.name != "nt":
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            return str(winreg.QueryValueEx(k, name)[0]) or None
    except OSError:
        return None


def _bridge_root(start: Path) -> Path:
    """向上找同时含 tools/ 与 work/ 的那层 = bridge 工作区。"""
    for up in [start] + list(start.parents):
        if (up / "tools").is_dir() and (up / "work").is_dir():
            return up
    return start


ROOT = Path(_env("TIA_BRIDGE_DIR") or _bridge_root(Path(__file__).resolve().parent))
V5 = ROOT.parent / "v5" if (ROOT.parent / "v5").is_dir() else ROOT.parent
DB = ROOT / "work" / "tia_self.db"

# s7dcl_lint 可能在同目录（交付版）或在 tools/lad（升格后）
for _cand in (Path(__file__).resolve().parent, ROOT / "tools" / "lad"):
    if (_cand / "s7dcl_lint.py").is_file():
        sys.path.insert(0, str(_cand))
        break
import s7dcl_lint  # noqa: E402  导入前检查器：过不了的块不入库

CJK = r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
RE_CJK = re.compile(f"([{CJK}])")
RE_WS = re.compile(r"[ \t\r\f\v]+")

RE_BLOCK_START = re.compile(
    r"^(ORGANIZATION_BLOCK|FUNCTION_BLOCK|FUNCTION|DATA_BLOCK|TYPE)\b\s*(?P<name>\"([^\"]|\"\")*\"|\w+)?",
    re.I,
)
RE_MD_HEAD = re.compile(r"^(#{1,3})\s+(.*)$")

SKIP_DIRS = {"_demo", "_selftest", "_backup", "__pycache__", ".git", "node_modules"}


def seg(text: str) -> str:
    """CJK 逐字切开，英文按词保留（与 docsearch 同一套规则）。"""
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


# ---------------------------------------------------------------- 切片

def split_blocks(text: str) -> list[tuple[str, str, int]]:
    """把一份 SD/SCL 文本按块切开，返回 [(kind, name, line, body)]。"""
    lines = text.lstrip("\ufeff").splitlines()
    out: list[tuple[str, str, int]] = []
    kind = ""
    name = ""
    start = 0
    buf: list[str] = []
    for i, ln in enumerate(lines, 1):
        s = ln.strip()
        if not kind:
            m = RE_BLOCK_START.match(s)
            if m:
                kind = m.group(1).upper()
                raw = (m.group("name") or "").strip()
                name = raw.strip('"')
                start = i
                buf = [ln]
            continue
        buf.append(ln)
        if re.match(rf"^END_{kind}\b", s, re.I):
            out.append((kind, name or f"@{start}", start, "\n".join(buf)))
            kind, name, buf = "", "", []
    if buf:            # 尾部残缺块也收，宁可让检索看到
        out.append((kind or "FRAG", name or f"@{start}", start, "\n".join(buf)))
    if not out and text.strip():
        out.append(("FILE", "整文件", 1, text))
    return out


def split_md(text: str) -> list[tuple[str, str, int]]:
    """md 按标题切，经验笔记一篇动辄几百行，整篇喂进去检索没意义。"""
    lines = text.splitlines()
    out: list[tuple[str, str, int]] = []
    title = "开篇"
    start = 1
    buf: list[str] = []
    for i, ln in enumerate(lines, 1):
        m = RE_MD_HEAD.match(ln)
        if m and buf and "\n".join(buf).strip():
            out.append(("MD", title, start, "\n".join(buf)))
            buf = []
            start = i
        if m:
            title = m.group(2).strip()[:60]
            if not buf:
                start = i
        buf.append(ln)
    if "\n".join(buf).strip():
        out.append(("MD", title, start, "\n".join(buf)))
    return out


# ---------------------------------------------------------------- 收集

def iter_corpus():
    """产出 (kind, lang, path, block_name, line, body)。"""
    seen: set[str] = set()

    def emit(kind: str):
        for p in sorted(ROOT.rglob(f"*.{kind}")):
            parts = set(p.parts)
            if parts & SKIP_DIRS:
                continue
            if len(p.relative_to(ROOT).parts) > 6:      # work/ 下深拷贝层不去
                pass
            try:
                text = p.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError) as e:
                print(f"[skip] {p.name}: {e}", flush=True)
                continue
            rel = str(p.relative_to(ROOT))
            if kind == "s7dcl":
                issues = s7dcl_lint.lint(p, p.read_text(encoding="utf-8-sig"))
                errs = [i for i in issues if i.level == "error"]
                if errs:
                    print(f"[skip-err] {rel}: {errs[0].code} L{errs[0].line}", flush=True)
                    continue
                lang = "LAD"
                mL = s7dcl_lint.RE_LANG.search(text)
                if mL:
                    lang = mL.group(1)
            else:
                lang = "SCL"
            mt = p.stat().st_mtime
            for bk, nm, line, body in split_blocks(text):
                h = hashlib.sha1(body.encode("utf-8")).hexdigest()[:16]
                if h in seen:
                    continue
                seen.add(h)
                yield (kind, lang, rel, nm, line, body, mt)

    yield from emit("s7dcl")
    yield from emit("scl")

    docs: list[Path] = []
    docs += sorted((V5 / "补充").glob("*.md")) if (V5 / "补充").is_dir() else []
    docs += sorted((ROOT / ".dsh" / "skills" / "tia-plc").rglob("*.md"))
    for extra in ("tools/README.md",):
        q = ROOT / extra
        if q.is_file():
            docs.append(q)
    rev = Path(__file__).resolve().parent.parent / "skill_review"
    docs += sorted(rev.glob("*.md")) if rev.is_dir() else []

    for p in docs:
        try:
            text = p.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError) as e:
            print(f"[skip] {p.name}: {e}", flush=True)
            continue
        rel = str(p)
        if p.is_relative_to(ROOT):
            rel = str(p.relative_to(ROOT))
        elif p.is_relative_to(V5):
            rel = "v5/" + str(p.relative_to(V5))
        mt = p.stat().st_mtime
        for bk, nm, line, body in split_md(text):
            if len(body) < 40:
                continue
            h = hashlib.sha1(body.encode("utf-8")).hexdigest()[:16]
            if h in seen:
                continue
            seen.add(h)
            yield ("md", "MD", rel, nm, line, body, mt)


MAX_PER_NAME = 6      # 同名块最多留几份；56 份迭代版「伺服运动控制库」会淹掉检索


def fold_same_name(rows):
    """同名块折叠：按修改时间新→旧，同内容（忽略空白）只留一份，最多留 MAX_PER_NAME 份。

    本机 work 下同一库文件被复制进 src_half/src_one/src_one2… 反复迭代，
    不折叠的话检索前三名全是同一份代码的不同抄本。
    """
    groups: dict[tuple[str, str], list] = {}
    out: list = []
    out_pass_md: list = []
    folded = {}
    for r in rows:
        if r[0] == "md":          # md 按同名标题折叠会误删整篇（"问题"、"改成什么"这种小节名到处都有）
            out_pass_md.append(r)
            continue
        groups.setdefault((r[0], r[3]), []).append(r)
    for key, items in groups.items():
        items.sort(key=lambda r: -r[6])
        keep = []
        seen_norm = set()
        for r in items:
            h = hashlib.sha1(re.sub(r"\s+", "", r[5]).encode("utf-8")).hexdigest()[:16]
            if h in seen_norm:
                continue
            seen_norm.add(h)
            keep.append(r)
            if len(keep) >= MAX_PER_NAME:
                break
        if len(keep) < len(items):
            folded[key[1]] = (len(items), len(keep))
        out.extend(keep)
    return out + out_pass_md, folded


# ---------------------------------------------------------------- 建库

SCHEMA = """
CREATE TABLE IF NOT EXISTS blocks(
    id INTEGER PRIMARY KEY, kind TEXT, lang TEXT, path TEXT,
    name TEXT, line INTEGER, text TEXT, quality INTEGER DEFAULT 1);
CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(
    name, body, tokenize='unicode61');
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
"""


def build(rebuild: bool = False) -> int:
    DB.parent.mkdir(parents=True, exist_ok=True)
    if rebuild and DB.exists():
        DB.unlink()
    con = sqlite3.connect(DB)
    con.executescript(SCHEMA)
    con.execute("DELETE FROM blocks")
    con.execute("DELETE FROM fts")
    t0 = time.time()
    rows = list(iter_corpus())
    rows, folded = fold_same_name(rows)
    for k, (a, b) in folded.items():
        print(f"[fold] 同名块 {k}: {a} -> {b}（新→旧，去空白重复）", flush=True)

    n = 0
    stat: dict[str, int] = {}
    for kind, lang, rel, nm, line, body, _mt in rows:
        if kind == "md":
            q = 2 if len(body) > 400 else 1
        else:
            rungs = body.count("RUNG wire#powerrail") or body.count("RUNG")
            q = (2 if rungs else 0) + (1 if len(body) > 500 else 0)
        cur = con.execute(
            "INSERT INTO blocks(kind,lang,path,name,line,text,quality) VALUES(?,?,?,?,?,?,?)",
            (kind, lang, rel, nm, line, body, q),
        )
        con.execute(
            "INSERT INTO fts(rowid,name,body) VALUES(?,?,?)",
            (cur.lastrowid, seg(f"{nm} {rel}"), seg(body)),
        )
        n += 1
        stat[kind] = stat.get(kind, 0) + 1
        if n % 200 == 0:
            con.commit()
    try:
        con.execute("INSERT INTO fts(fts) VALUES('optimize')")
    except sqlite3.OperationalError:
        pass
    con.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('built',?)", (time.strftime("%Y-%m-%d %H:%M"),))
    con.commit()
    cnt = con.execute("SELECT count(*) FROM blocks").fetchone()[0]
    print(f"\n入库 {cnt} 块（{stat}），耗时 {time.time()-t0:.1f}s")
    print(f"库：{DB}（{DB.stat().st_size/1048576:.1f} MB）")
    con.close()
    return 0


def stats() -> int:
    if not DB.exists():
        print(f"索引不存在：{DB}（先跑本脚本不带参数）")
        return 2
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    print(f"库：{DB}（{DB.stat().st_size/1048576:.1f} MB）")
    built = con.execute("SELECT v FROM meta WHERE k='built'").fetchone()
    print(f"建库时间：{built[0] if built else '?'}")
    for row in con.execute(
        "SELECT kind, lang, count(*), count(DISTINCT path) FROM blocks GROUP BY kind, lang ORDER BY 3 DESC"
    ):
        print(f"  {row[0]:<6} {row[1]:<5} {row[2]:>4} 块 / {row[3]:>3} 文件")
    print("  按块名 top:")
    for row in con.execute("SELECT name, count(*) c FROM blocks WHERE kind!='md' GROUP BY name ORDER BY c DESC LIMIT 8"):
        print(f"    {row[1]:>3}x {row[0]}")
    con.close()
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="建自有语料 FTS5 索引")
    ap.add_argument("--rebuild", action="store_true", help="删库重建")
    ap.add_argument("--stats", action="store_true", help="只看统计")
    ap.add_argument("--db", default=str(DB))
    args = ap.parse_args(argv)
    globals()["DB"] = Path(args.db)
    if args.stats:
        return stats()
    return build(rebuild=args.rebuild)


if __name__ == "__main__":
    sys.exit(main())
