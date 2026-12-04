# -*- coding: utf-8 -*-
"""改动核对清单 —— 给一棵目录（或一组文件）做 sha256 快照，两次快照可 diff。

为什么单独一个工具：`update_blocks.py` 已经有块级 `block_hash()`（导出 .s7dcl 后
规范化再哈希），但它只能落在 TIA 里跑。真正出问题时最常要回答的是两个**不需要
TIA** 的问题：

  1. 这次操作前后，源文件有没有被意外改动？（本工具 scan 两次 + diff）
  2. 同一份源，两次重建出来的块字节是不是一样？（verify_roundtrip 存 run 清单）

所以这里只管"文件树 → 哈希表 → 差异"，不碰 TIA、不猜格式。

用法：
    python tools/git/manifest.py scan work/motion_sim/src --out before.json
    python tools/git/manifest.py scan work/motion_sim/src --out after.json
    python tools/git/manifest.py diff before.json after.json

    # 只记某几类文件（默认 *.scl *.s7dcl *.s7res *.xml *.json *.md）
    python tools/git/manifest.py scan . --pattern "*.scl" --pattern "*.s7dcl"

    # 给机器读
    python tools/git/manifest.py diff a.json b.json --json

退出码：diff 有差异 → 1；无差异 → 0；参数/文件错 → 2。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

DEFAULT_PATTERNS = ("*.scl", "*.s7dcl", "*.s7res", "*.xml", "*.json", "*.md")
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".pnpm-store", ".svn", "_versions"}


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def iter_files(roots, patterns, recursive: bool):
    """展开 roots（文件或目录）→ 去重后的文件列表，跳过 SKIP_DIRS。"""
    seen = set()
    out = []
    pats = [p.lower() for p in patterns]

    def add(p: Path):
        rp = p.resolve()
        if rp in seen or not rp.is_file():
            return
        seen.add(rp)
        out.append(rp)

    for root in roots:
        root = Path(root)
        if root.is_file():
            add(root)
            continue
        if not root.is_dir():
            raise FileNotFoundError(f"不存在：{root}")
        it = root.rglob("*") if recursive else root.glob("*")
        for p in it:
            if any(part in SKIP_DIRS for part in p.parts):
                continue
            if any(p.match(pat) for pat in pats):
                add(p)
    return sorted(out)


def scan(roots, patterns=DEFAULT_PATTERNS, recursive=True) -> dict:
    files = iter_files(roots, patterns, recursive)
    base = Path(roots[0]).resolve()
    if base.is_file():
        base = base.parent
    entries = {}
    for f in files:
        try:
            rel = f.relative_to(base).as_posix()
        except ValueError:
            rel = f.as_posix()
        st = f.stat()
        entries[rel] = {"sha256": sha256_of(f), "size": st.st_size}
    return {
        "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "root": base.as_posix(),
        "patterns": list(patterns),
        "count": len(entries),
        "files": entries,
    }


def diff_snapshots(old: dict, new: dict) -> dict:
    a, b = old.get("files", {}), new.get("files", {})
    added = sorted(k for k in b if k not in a)
    removed = sorted(k for k in a if k not in b)
    changed = sorted(k for k in a if k in b and a[k]["sha256"] != b[k]["sha256"])
    return {"added": added, "removed": removed, "changed": changed,
            "same": sorted(k for k in a if k in b and a[k]["sha256"] == b[k]["sha256"])}


def describe(d: dict, old: dict | None = None) -> list[str]:
    lines = []
    for key, tag in (("added", "+ 新增"), ("removed", "- 删除"), ("changed", "~ 改动")):
        for name in d[key]:
            extra = ""
            if key == "changed" and old is not None:
                o = old.get("files", {}).get(name, {}).get("size", 0)
                n = d.get("_new", {}).get(name, {}).get("size", 0)
                if o and n and o != n:
                    extra = f"  ({o} → {n} B)"
            lines.append(f"{tag}  {name}{extra}")
    return lines


def main() -> int:
    ap = argparse.ArgumentParser(description="文件树 sha256 快照与差异")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_scan = sub.add_parser("scan", help="给目录/文件做快照")
    p_scan.add_argument("paths", nargs="+")
    p_scan.add_argument("--out", "-o", help="输出 json（不写则打印到 stdout）")
    p_scan.add_argument("--pattern", action="append", help="可重复，默认 6 类")
    p_scan.add_argument("--no-recursive", action="store_true")

    p_diff = sub.add_parser("diff", help="比较两个快照")
    p_diff.add_argument("old")
    p_diff.add_argument("new")
    p_diff.add_argument("--json", action="store_true", help="机器可读输出")
    p_diff.add_argument("--quiet", action="store_true", help="只给退出码")

    args = ap.parse_args()

    if args.cmd == "scan":
        pats = tuple(args.pattern) if args.pattern else DEFAULT_PATTERNS
        data = scan(args.paths, pats, not args.no_recursive)
        text = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)
        if args.out:
            out = Path(args.out)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text + "\n", encoding="utf-8")
            print(f"已写 {out}（{data['count']} 个文件，根 {data['root']}）")
        else:
            print(text)
        return 0

    try:
        old = json.loads(Path(args.old).read_text(encoding="utf-8"))
        new = json.loads(Path(args.new).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        print(f"读快照失败：{e}")
        return 2

    d = diff_snapshots(old, new)
    d["_new"] = new.get("files", {})
    if args.json:
        out = {k: d[k] for k in ("added", "removed", "changed")}
        out["same_count"] = len(d["same"])
        print(json.dumps(out, ensure_ascii=False, indent=2))
    elif not args.quiet:
        lines = describe(d, old)
        print(f"旧：{args.old}（{old.get('count', '?')} 个）")
        print(f"新：{args.new}（{new.get('count', '?')} 个）")
        if not lines:
            print("无差异：文件集合与内容哈希完全一致")
        else:
            print(f"差异 {len(lines)} 处：")
            for ln in lines:
                print("  " + ln)
    return 1 if (d["added"] or d["removed"] or d["changed"]) else 0


if __name__ == "__main__":
    sys.exit(main())
