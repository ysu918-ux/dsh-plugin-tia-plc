# -*- coding: utf-8 -*-
"""建 TIA Portal 本地帮助全文索引（SQLite FTS5，v4 同源统一版）。

语料：%ProgramFiles%/Siemens/Automation/Portal V21/Help/<lang>/*.zip
  探测顺序：TIA_HELP_ROOT > TIA_PORTAL_DIR/Help > C/D/E 盘 Portal* > %ProgramFiles% 默认。

索引落点优先级：
  1. 环境变量 TIA_DOC_DB_DIR
  2. 环境变量 TIA_BRIDGE_DIR/work/docsearch
  3. bridge/work/docsearch（同级或本脚本就在 bridge 内）
  4. <当前包>/work/docsearch

用法：
  python build_index.py                     # 默认 zh-CN → tia_help.db
  python build_index.py --lang en           # 英文 en-US → tia_help_en.db
  python build_index.py --langs zh-CN en-US # 合并中英 → tia_help.db
"""
from __future__ import annotations

import argparse
import os
import re
import sqlite3
import sys
import time
import zipfile
from html.parser import HTMLParser
from pathlib import Path

LANG_ALIAS = {
    "zh": "zh-CN",
    "zh-cn": "zh-CN",
    "en": "en-US",
    "en-us": "en-US",
}


def _env(name: str) -> str | None:
    """先读进程环境，再读当前用户的注册表环境变量。

    setx 只写注册表，已经在跑的进程（编辑器、MCP 宿主、DSH）拿不到新值，
    表现为"明明设了变量，脚本还说索引不存在"。Windows 上补一次注册表查询即可。
    """
    val = os.environ.get(name)
    if val:
        return val
    if os.name != "nt":
        return None
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            val, _ = winreg.QueryValueEx(key, name)
        return str(val) or None
    except OSError:
        return None


def _has_db(d: Path) -> bool:
    return (d / "tia_help.db").is_file() or (d / "tia_help_en.db").is_file()


def _probe_data_dirs(bases: list[Path]) -> Path | None:
    """索引可能被挪到包外的伴生数据目录（交付包不带 381 MB 的 .db 时）。

    在基准目录里找 ``docsearch/``、``work/docsearch/`` 与 ``<名字>-data/docsearch/``
    （如 ``v5-data/docsearch``），命中就就地使用，省掉"必须设环境变量"这一步。
    """
    for base in bases:
        if base is None:
            continue
        cands = [base / "docsearch", base / "work" / "docsearch"]
        try:
            cands += sorted(base.glob("*-data/docsearch"))
            cands += sorted(p for p in base.glob("*-data") if p.is_dir())
        except OSError:
            pass
        for cand in cands:
            if _has_db(cand):
                return cand
    return None


def _find_doc_db_dir() -> Path:
    env_dir = _env("TIA_DOC_DB_DIR")
    if env_dir:
        return Path(env_dir)
    env_bridge = _env("TIA_BRIDGE_DIR")
    if env_bridge:
        return Path(env_bridge) / "work" / "docsearch"

    here = Path(__file__).resolve()
    # 布局 A：bridge/tools/docsearch/build_index.py → bridge/work/docsearch
    if here.parent.name == "docsearch" and here.parents[1].name == "tools":
        bridge = here.parents[2]
        default = bridge / "work" / "docsearch"
        if _has_db(default):
            return default
        return _probe_data_dirs([bridge.parent, bridge.parent.parent]) or default

    # 布局 B：tia-portal-assistant/scripts/build_index.py → 优先同级 bridge/work/docsearch
    pkg = here.parents[1]
    candidates: list[Path] = []
    env_skill = _env("TIA_SKILL_DIR")
    if env_skill:
        candidates.append(Path(env_skill) / "bridge")
    candidates.append(pkg.parent / "bridge")
    candidates.append(pkg.parent / "TIA-Skill" / "bridge")
    for cand in candidates:
        if _has_db(cand / "work" / "docsearch"):
            return cand / "work" / "docsearch"
    for cand in candidates:
        if cand.is_dir():
            return _probe_data_dirs([cand]) or (cand / "work" / "docsearch")
    default = pkg / "work" / "docsearch"
    if _has_db(default):
        return default
    return _probe_data_dirs([pkg.parent, pkg.parent.parent]) or default


def _find_help_root() -> str:
    env_help = os.environ.get("TIA_HELP_ROOT")
    if env_help:
        return env_help
    env_portal = os.environ.get("TIA_PORTAL_DIR") or os.environ.get("TiaPortalLocation")
    if env_portal:
        return str(Path(env_portal) / "Help")
    for drive in ("C", "D", "E"):
        base = Path(f"{drive}:/Program Files/Siemens/Automation")
        if base.is_dir():
            vers = sorted(
                (d for d in base.iterdir() if d.is_dir() and d.name.lower().startswith("portal")),
                key=lambda p: p.name,
                reverse=True,
            )
            if vers and (vers[0] / "Help").is_dir():
                return str(vers[0] / "Help")
    return str(
        Path(os.environ.get("ProgramFiles", "C:/Program Files"))
        / "Siemens/Automation/Portal V21/Help"
    )


HELP_ROOT = _find_help_root()
_DB_DIR = _find_doc_db_dir()
DEFAULT_DB = str(_DB_DIR / "tia_help.db")

CJK = r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
RE_CJK = re.compile(f"([{CJK}])")
RE_WS = re.compile(r"[ \t\r\f\v]+")
RE_MULTI_NL = re.compile(r"\n{3,}")


def seg(text: str) -> str:
    """把 CJK 字符单独切出来，英文/数字按词保留。"""
    out = []
    for chunk in re.split(f"([{CJK}]+)", text):
        if not chunk:
            continue
        if re.fullmatch(f"[{CJK}]+", chunk):
            out.append(" ".join(chunk))
        else:
            out.append(RE_WS.sub(" ", chunk))
    return " ".join(x for x in out if x).strip()


class TextExtract(HTMLParser):
    SKIP = {"script", "style", "head", "noscript"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.buf: list[str] = []
        self.title: list[str] = []
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag in ("p", "br", "div", "li", "tr", "h1", "h2", "h3", "h4", "td", "th"):
            self.buf.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._skip:
            return
        if self._in_title:
            self.title.append(data)
        else:
            self.buf.append(data)

    def text(self):
        raw = "".join(self.buf)
        raw = RE_WS.sub(" ", raw)
        raw = re.sub(r" *\n *", "\n", raw)
        return RE_MULTI_NL.sub("\n\n", raw).strip()


def html_to_text(data: bytes) -> tuple[str, str]:
    s = ""
    for enc in ("utf-8", "cp1252", "latin-1"):
        try:
            s = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    s = s.lstrip("\ufeff")
    p = TextExtract()
    try:
        p.feed(s)
    except Exception:
        return "", ""
    return (" ".join(p.title).strip(), p.text())


def iter_pages(zip_path: str, lang: str):
    book = os.path.basename(zip_path)[: -len(".zip")]
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            name = info.filename
            if not name.lower().endswith((".htm", ".html")):
                continue
            if info.file_size < 400:
                continue
            try:
                data = z.read(info)
            except Exception:
                continue
            title, body = html_to_text(data)
            if len(body) < 120:
                continue
            yield book, f"{lang}/{book}/{name}", title or body[:60], body


def _normalize_langs(langs: list[str]) -> list[str]:
    out: list[str] = []
    for raw in langs:
        norm = LANG_ALIAS.get(raw.strip().lower(), raw.strip())
        if norm and norm not in out:
            out.append(norm)
    return out or ["zh-CN"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--langs", nargs="+", default=None, help="帮助语言目录列表，如 zh-CN en-US")
    ap.add_argument("--lang", default=None, help="快捷别名：zh (=zh-CN) / en (=en-US，默认写 tia_help_en.db)")
    ap.add_argument("--db", default=None, help="输出 SQLite 路径")
    ap.add_argument("--rebuild", action="store_true", help="删库重建")
    args = ap.parse_args()

    raw_langs = list(args.langs) if args.langs else ([args.lang] if args.lang else ["zh-CN"])
    langs = _normalize_langs(raw_langs)

    if args.db:
        db_path = args.db
    elif langs == ["en-US"]:
        db_path = str(_DB_DIR / "tia_help_en.db")
    else:
        db_path = DEFAULT_DB

    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    if args.rebuild and os.path.exists(db_path):
        os.remove(db_path)

    con = sqlite3.connect(db_path)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=OFF")
    con.execute(
        "CREATE VIRTUAL TABLE IF NOT EXISTS docs USING fts5("
        "book, path UNINDEXED, title, body, tokenize='unicode61')"
    )
    done = con.execute("SELECT count(*) FROM docs").fetchone()[0]
    print(f"[db] exists rows={done}", flush=True)

    t0 = time.time()
    total = 0
    for lang in langs:
        base = os.path.join(HELP_ROOT, lang)
        if not os.path.isdir(base):
            print(f"[skip] {base} 不存在", flush=True)
            continue
        zips = sorted(f for f in os.listdir(base) if f.lower().endswith(".zip"))
        print(f"[lang] {lang}: {len(zips)} 本", flush=True)
        batch: list[tuple] = []
        for i, zf in enumerate(zips, 1):
            try:
                for book, path, title, body in iter_pages(os.path.join(base, zf), lang):
                    batch.append((book, path, title, seg(body)))
                    total += 1
            except Exception as e:  # noqa: BLE001
                print(f"[warn] {zf}: {e}", flush=True)
            if len(batch) >= 400:
                con.executemany("INSERT INTO docs(book,path,title,body) VALUES(?,?,?,?)", batch)
                con.commit()
                batch.clear()
            if i % 25 == 0:
                el = time.time() - t0
                print(f"  {i}/{len(zips)} 本, {total} 页, {el:.0f}s", flush=True)
        if batch:
            con.executemany("INSERT INTO docs(book,path,title,body) VALUES(?,?,?,?)", batch)
            con.commit()

    try:
        con.execute("INSERT INTO docs(docs) VALUES('optimize')")
    except sqlite3.OperationalError:
        pass
    con.commit()
    n = con.execute("SELECT count(*) FROM docs").fetchone()[0]
    con.close()
    print(f"[done] rows={n} 用时 {time.time() - t0:.0f}s -> {db_path}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
