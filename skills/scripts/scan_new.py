# -*- coding: utf-8 -*-
"""扫 C/D 盘，列出指定日期以来新增或修改的文件，按目录聚合。

为什么不用资源管理器"按修改日期排序"：它会把系统目录也扫出来，
噪音太大；这里直接跳过系统目录和回收站，并且按"目录 + 大小"聚合，
一眼能看出是哪块变大了。

用法：
  python scan_new.py --since 2026-11-16 [--roots C:/ D:/] [--top 30] [--json out.json]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

_SYS = os.environ.get("SystemDrive", "C:")
SKIP_ABS = [
    os.path.join(_SYS, "Windows"),
    os.path.join(_SYS, "System Volume Information"),
    os.path.join(_SYS, "ProgramData", "Package Cache"),
    os.path.join(_SYS, "ProgramData", "Microsoft", "Windows Defender"),
    os.path.join(_SYS, "Users", "Public"),
]
# 这些目录名在任何盘上都不该扫（回收站、系统卷信息、依赖缓存）
SKIP_DIR_NAMES = {"$recycle.bin", "system volume information", "node_modules", ".git",
                  "__pycache__", ".pnpm-store", ".svn"}
SKIP_NAMES = {"node_modules", ".git", "__pycache__", ".pnpm-store", ".svn"}


def skipped(path: str) -> bool:
    low = path.lower().rstrip(os.sep)
    for s in SKIP_ABS:
        if low == s.lower() or low.startswith(s.lower() + os.sep):
            return True
    return any(part in SKIP_DIR_NAMES for part in low.split(os.sep))


def walk(root: str, since: float, out: list, dead: list):
    stack = [root]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                entries = list(it)
        except (PermissionError, OSError):
            dead.append(d)
            continue
        for e in entries:
            p = e.path
            if skipped(p):
                continue
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            if e.is_dir(follow_symlinks=False):
                if e.name in SKIP_NAMES:
                    continue
                if st.st_mtime >= since:
                    out.append((p, -1, st.st_mtime, True))
                stack.append(p)
            else:
                if st.st_mtime >= since:
                    out.append((p, st.st_size, st.st_mtime, False))


def bucket(path: str, depth: int = 3) -> str:
    parts = Path(path).parts
    return os.sep.join(parts[:depth])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-11-16")
    ap.add_argument("--roots", nargs="+", default=[r"C:\ ", r"D:\ "])
    ap.add_argument("--top", type=int, default=30)
    ap.add_argument("--json", default="")
    a = ap.parse_args()

    since = datetime.strptime(a.since, "%Y-%m-%d").timestamp()
    roots = [r.strip() for r in a.roots]
    t0 = time.time()
    rows, dead = [], []
    for r in roots:
        if os.path.isdir(r):
            walk(r, since, rows, dead)
        else:
            print(f"跳过不存在的根：{r}")

    files = [x for x in rows if not x[3]]
    dirs = [x for x in rows if x[3]]
    total = sum(f[1] for f in files)

    print(f"扫描用时 {time.time() - t0:.0f}s  根={roots}")
    print(f"新增/修改的文件 {len(files)} 个，合计 {total / 2**20:.1f} MB；新目录 {len(dirs)} 个"
          f"；无权限目录 {len(dead)} 个\n")

    by_day = defaultdict(lambda: [0, 0])
    for p, sz, mt, _ in files:
        d = datetime.fromtimestamp(mt).strftime("%Y-%m-%d")
        by_day[d][0] += 1
        by_day[d][1] += sz
    for d in sorted(by_day):
        n, sz = by_day[d]
        print(f"  {d}: {n} 个文件 {sz / 2**20:.1f} MB")
    print()

    for d in sorted(by_day):
        agg = defaultdict(lambda: [0, 0])
        for p, sz, mt, _ in files:
            if datetime.fromtimestamp(mt).strftime("%Y-%m-%d") != d:
                continue
            b = bucket(p, 3)
            agg[b][0] += 1
            agg[b][1] += sz
        print(f"== {d} 按目录（前 {a.top}）==")
        for b, (n, sz) in sorted(agg.items(), key=lambda kv: -kv[1][1])[:a.top]:
            print(f"  {sz / 2**20:8.1f} MB  {n:5d} 个  {b}")
        print()

    print(f"== 最大的 20 个文件 ==")
    for p, sz, mt, _ in sorted(files, key=lambda x: -x[1])[:20]:
        print(f"  {sz / 2**20:8.1f} MB  {datetime.fromtimestamp(mt):%m-%d %H:%M}  {p}")

    if a.json:
        Path(a.json).write_text(json.dumps(
            [{"path": p, "size": sz, "mtime": datetime.fromtimestamp(mt).isoformat()}
             for p, sz, mt, _ in files], ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\n明细已写 {a.json}")


if __name__ == "__main__":
    main()
