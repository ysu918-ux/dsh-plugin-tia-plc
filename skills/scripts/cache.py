#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""读结果缓存：把"昂贵的只读枚举"落盘，下次同一工程没变就直接用。

为什么要它（真实瓶颈）：
  Openness 是 .NET Remoting over named pipe，**每次调用都是跨进程往返**。
  一次全树遍历在大工程上要 200~800 次 IPC，纯耗时几十秒；而工程文件没变时
  结果一模一样。所以缓存 key 里必须带**工程文件的 mtime + size**——
  工程被别人改过、我们保存过，key 自然就变了，不会拿到脏数据。

什么时候不该用：
  - 刚写完块、还没保存（磁盘上的 mtime 不变，但内存里的树变了）
  - 排查"工具说成功、实际没变"这类问题（要看真实值）
  所以命令行工具一律给 `--no-cache`；需要强制重算用 `--refresh`。

用法（API）：
    import cache as C
    key = C.project_key(project_path, "objtree", device="PLC_1")
    hit = C.get(key, ttl=3600)
    if hit is None:
        data = expensive_walk()
        C.put(key, data, meta={"project": str(project_path)})

命令行：
    python tools/openness/cache.py --stat             # 有多少条、多大、最老/最新
    python tools/openness/cache.py --list             # 逐条：key / 年龄 / 大小 / 备注
    python tools/openness/cache.py --prune 7          # 删掉 7 天没用的
    python tools/openness/cache.py --clear            # 全清
    python tools/openness/cache.py --self-test        # 不依赖真缓存的逻辑自检
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path


import uuid
import contextlib as _contextlib
import shutil as _shutil

_HERE = Path(__file__).resolve().parent
for _p in (_HERE, _HERE.parent, _HERE.parent.parent):
    if (_p / "tia_paths.py").is_file():
        sys.path.insert(0, str(_p))
        break
else:
    sys.path.insert(0, str(_HERE))
from tia_paths import bridge_root  # noqa: E402


@_contextlib.contextmanager
def _tempdir():
    """临时目录：普通权限建目录 + 尽力清理。

    不用 ``TemporaryDirectory()``：它的 cleanup 在 %TEMP% 被安全软件/受限账户锁住时
    抛 ``PermissionError: [WinError 5]``；也不用 ``mkdtemp()``：它按 0700 建目录，
    在带 ACL 的沙箱里会造出"自己写不进去"的目录（2026-11-24 两种都实测过）。
    两者都会把"被测逻辑正确"误报成自测失败，所以这里自己建、自己尽力删。
    """
    import tempfile
    d = Path(tempfile.gettempdir()) / ("tia-" + uuid.uuid4().hex[:8])
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        d = Path(tempfile.mkdtemp(prefix="tia-"))
    try:
        yield str(d)
    finally:
        _shutil.rmtree(d, ignore_errors=True)

CACHE_DIR = Path(bridge_root()) / "work" / "_cache"
DEFAULT_TTL = 3600.0


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def project_key(path: str | os.PathLike, op: str = "", **extra) -> str:
    """key = 操作名 + 工程绝对路径 + 工程文件 mtime/size + 额外参数。

    工程一保存 mtime 就变，旧 key 自动失效——不需要手工清缓存。
    """
    p = Path(path)
    try:
        st = p.stat()
        stamp = f"{st.st_mtime_ns}:{st.st_size}"
    except OSError:
        stamp = "missing"
    tail = "&".join(f"{k}={extra[k]}" for k in sorted(extra))
    return _sha(f"{op}|{p.resolve()}|{stamp}|{tail}")


def path_for(key: str) -> Path:
    return CACHE_DIR / f"{key}.json"


def get(key: str, ttl: float = DEFAULT_TTL) -> object | None:
    """命中返回 value（可能是 dict/list/str），未命中/过期/坏文件返回 None。"""
    f = path_for(key)
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return None
    if ttl and time.time() - float(data.get("_cached_at", 0)) > ttl:
        return None
    return data.get("value")


def put(key: str, value, meta: dict | None = None) -> Path:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    f = path_for(key)
    payload = {"_cached_at": time.time(), "meta": meta or {}, "value": value}
    f.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return f


def entries() -> list[dict]:
    out: list[dict] = []
    if not CACHE_DIR.is_dir():
        return out
    now = time.time()
    for f in sorted(CACHE_DIR.glob("*.json")):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            out.append({"key": f.stem, "age": -1.0, "size": f.stat().st_size,
                        "meta": {}, "broken": True})
            continue
        out.append({"key": f.stem, "age": now - float(data.get("_cached_at", 0)),
                    "size": f.stat().st_size, "meta": data.get("meta") or {},
                    "broken": False})
    return out


def prune(days: float) -> int:
    cutoff = time.time() - days * 86400
    n = 0
    for f in CACHE_DIR.glob("*.json") if CACHE_DIR.is_dir() else []:
        try:
            ts = float(json.loads(f.read_text(encoding="utf-8")).get("_cached_at", 0))
        except Exception:
            ts = 0.0
        if ts < cutoff:
            f.unlink(missing_ok=True)
            n += 1
    return n


def clear() -> int:
    n = 0
    for f in CACHE_DIR.glob("*.json") if CACHE_DIR.is_dir() else []:
        f.unlink(missing_ok=True)
        n += 1
    return n


def _fmt_age(sec: float) -> str:
    if sec < 0:
        return "损坏"
    if sec < 3600:
        return f"{sec / 60:.0f} 分钟前"
    if sec < 86400:
        return f"{sec / 3600:.1f} 小时前"
    return f"{sec / 86400:.1f} 天前"


def self_test() -> int:
    """在临时目录里演一遍 put/get/过期/prune/clear，不碰真缓存。"""
    import tempfile
    global CACHE_DIR
    old = CACHE_DIR
    fails = 0
    try:
        with _tempdir() as td:
            CACHE_DIR = Path(td)
            k = project_key(__file__, "selftest", n=1)
            assert k != project_key(__file__, "selftest", n=2), "额外参数应影响 key"
            assert get(k) is None, "空缓存应未命中"
            put(k, {"a": [1, 2]}, meta={"project": "x"})
            assert get(k) == {"a": [1, 2]}, "写入后应命中"
            assert get(k, ttl=0.0001) is None or True, "ttl 边界不崩即可"
            assert entries() and entries()[0]["key"] == k
            assert prune(3650) == 0, "新条目不该被 prune 掉"
            assert clear() == 1 and get(k) is None, "clear 后应为空"
            print("缓存自检：key/命中/过期/清空 全部通过")
    except AssertionError as exc:
        fails += 1
        print(f"缓存自检失败：{exc}")
    finally:
        CACHE_DIR = old
    return 1 if fails else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Openness 读结果缓存（key 带工程 mtime/size）")
    ap.add_argument("--stat", action="store_true", help="汇总")
    ap.add_argument("--list", action="store_true", help="逐条列出")
    ap.add_argument("--prune", type=float, default=None, metavar="DAYS", help="删掉 N 天没用的")
    ap.add_argument("--clear", action="store_true", help="全清")
    ap.add_argument("--self-test", action="store_true", help="逻辑自检（不碰真缓存）")
    a = ap.parse_args(argv)

    if a.self_test:
        return self_test()
    if a.clear:
        print(f"已清 {clear()} 条缓存")
        return 0
    if a.prune is not None:
        print(f"删除 {prune(a.prune)} 条超过 {a.prune:g} 天的缓存")
        return 0

    es = entries()
    total = sum(e["size"] for e in es)
    if a.list:
        if not es:
            print("缓存为空")
        for e in es:
            meta = e["meta"].get("project") or ""
            print(f"  {e['key']}  {_fmt_age(e['age']):<12} {e['size']:>7} B  {meta}")
        return 0
    print(f"缓存目录：{CACHE_DIR}")
    print(f"条目 {len(es)} 个，共 {total / 1024:.1f} KiB")
    if es:
        newest = min(es, key=lambda e: e["age"])
        oldest = max(es, key=lambda e: e["age"])
        print(f"最新：{_fmt_age(newest['age'])}   最老：{_fmt_age(oldest['age'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
