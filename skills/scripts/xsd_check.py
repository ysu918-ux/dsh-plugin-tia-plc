# -*- coding: utf-8 -*-
"""用西门子官方 SimaticML XSD 校验块 XML —— 兜底"导出的 XML 结构对不对"。

schema 从哪来：TIA 安装目录 `PublicAPI\\Vxx\\Schemas\\`（V18–V21 都有，本机 V21 是
21 个 .xsd）。这个位置**不要写死**，按下面的顺序找：

  1. 环境变量 `TIA_SCHEMAS_DIR`
  2. `%ProgramFiles%\\Siemens\\Automation\\Portal V*\\PublicAPI\\V*\\Schemas`
  3. 同上，`%ProgramFiles(x86)%`
  4. C–H 盘同上

为什么不能"整篇校验"：西门子只发**片段** schema，没有 Document/SW.Blocks 的顶层
schema，而且 21 个文件里有 12 个无 targetNamespace、9 个带（Motion/Technological
Objects）。同一元素名在多个文件里定义次数不同（本机 302 条声明里有 40 条重名），
所以整篇喂给 XMLSchema 一定报"元素无法判定"。本工具的做法是**逐元素校验**：

  * 只校验"唯一归属"的元素（只有一个 xsd 声明它），多义的跳过并计数；
  * 校验时剥掉命名空间（schema 是无命名空间的，SimaticML 带 v5/v6 命名空间）；
  * 结果按 (元素, 错误信息) 归一成签名。

版本噪声：西门子给的 XSD 是 2019 年那批，V21 导出的 XML 有 55 处左右"对不上"
（例如 `AttributeList` 的子元素 `Interface`，schema 里那版只允许 Boolean/Integer/
Real 属性）。这是**已知且无害**的，所以：

  默认        只报告，退出码 0（当体检用）
  --strict    有任何失配就退出 1
  --baseline  把本次签名存成基线；以后运行只报**新增**签名（退出 1），
              老签名视为已知噪声 —— 用来发现"导出结构真的变了"

用法：
    python tools/git/xsd_check.py 块.xml [更多.xml ...]
    python tools/git/xsd_check.py 目录/ --max-err 5
    python tools/git/xsd_check.py 块.xml --baseline work/_xsd/baseline.json
    python tools/git/xsd_check.py --schemas "D:\\...\\PublicAPI\\V21\\Schemas" 块.xml
退出码：0 通过/仅已知噪声；1 有问题（--strict 或新增签名）；2 环境问题。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

XSD = "{http://www.w3.org/2001/XMLSchema}"


def find_schemas_dir() -> Path | None:
    env = os.environ.get("TIA_SCHEMAS_DIR")
    if env:
        p = Path(env)
        return p if p.is_dir() else None
    roots = []
    for var in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        v = os.environ.get(var)
        if v:
            roots.append(Path(v))
    roots += [Path(f"{d}:/Program Files") for d in "CDEFGH"]
    seen = set()
    for root in roots:
        key = str(root).lower()
        if key in seen or not root.is_dir():
            continue
        seen.add(key)
        for portal in sorted(root.glob("Siemens/Automation/Portal V*"), reverse=True):
            for api in sorted(portal.glob("PublicAPI/V*"), reverse=True):
                for cand in (api / "Schemas", api):
                    if cand.is_dir() and any(cand.glob("*.xsd")):
                        return cand
    return None


def build_owners(schemas_dir: Path):
    """元素名 -> 声明它的 xsd（唯一才算），以及未采用的 xsd 列表。"""
    from lxml import etree

    owners: dict[str, set[str]] = {}
    ns_list = []
    for x in sorted(schemas_dir.glob("*.xsd")):
        try:
            root = etree.parse(str(x)).getroot()
        except Exception:  # noqa: BLE001
            continue
        if root.get("targetNamespace"):
            ns_list.append(x.name)
            continue
        for el in root.findall(f"{XSD}element"):
            name = el.get("name")
            if name:
                owners.setdefault(name, set()).add(x.name)
    unique = {n: next(iter(v)) for n, v in owners.items() if len(v) == 1}
    ambiguous = {n: sorted(v) for n, v in owners.items() if len(v) > 1}
    return unique, ambiguous, ns_list


def strip_ns(el):
    from lxml import etree

    new = etree.Element(el.tag.split("}")[-1], dict(el.attrib))
    new.text = el.text
    for child in el:
        if isinstance(child.tag, str):
            new.append(strip_ns(child))
    return new


def check_file(path: Path, unique, cache, schemas_dir: Path, max_err: int):
    """返回 (元素命中数, 通过数, [(签名, 元素, 信息)])"""
    from lxml import etree

    try:
        doc = etree.parse(str(path))
    except Exception as e:  # noqa: BLE001
        return 0, 0, [(f"parse|{type(e).__name__}", "文档", str(e).splitlines()[0][:160])]

    hits = ok = 0
    problems = []
    for el in doc.iter():
        if not isinstance(el.tag, str):
            continue
        name = el.tag.split("}")[-1]
        xsd = unique.get(name)
        if not xsd:
            continue
        hits += 1
        if xsd not in cache:
            try:
                cache[xsd] = etree.XMLSchema(etree.parse(str(schemas_dir / xsd)))
            except Exception:  # noqa: BLE001
                cache[xsd] = None
        schema = cache[xsd]
        if schema is None:
            continue
        try:
            sub = etree.fromstring(etree.tostring(strip_ns(el)))
            good = schema.validate(sub)
        except Exception as e:  # noqa: BLE001
            problems.append((f"build|{type(e).__name__}", name, str(e)[:120]))
            continue
        if good:
            ok += 1
            continue
        err = schema.error_log.last_error
        msg = (err.message if err is not None else "校验失败").strip()
        problems.append((f"{xsd}|{name}|{msg[:90]}", name, msg[:160]))
        if len(problems) >= max_err * 4:
            break
    return hits, ok, problems


def main() -> int:
    ap = argparse.ArgumentParser(description="SimaticML XSD 逐元素校验")
    ap.add_argument("paths", nargs="+", help="xml 文件或目录")
    ap.add_argument("--schemas", help="Schemas 目录（默认自动找）")
    ap.add_argument("--max-err", type=int, default=5, help="每文件最多打印几条")
    ap.add_argument("--baseline", help="基线 json；有则只报新增签名")
    ap.add_argument("--strict", action="store_true", help="有任何失配即退出 1")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    schemas_dir = Path(args.schemas) if args.schemas else find_schemas_dir()
    if not schemas_dir or not schemas_dir.is_dir():
        print("找不到 Schemas 目录：设 TIA_SCHEMAS_DIR，或用 --schemas 指定")
        print("典型位置：C:\\Program Files\\Siemens\\Automation\\Portal V21\\PublicAPI\\V21\\Schemas")
        return 2
    try:
        import lxml  # noqa: F401
    except ImportError:
        print("缺 lxml：pip install lxml")
        return 2

    unique, ambiguous, ns_xsds = build_owners(schemas_dir)
    if not unique:
        print(f"{schemas_dir} 里没读到可用 xsd")
        return 2

    files: list[Path] = []
    for p in map(Path, args.paths):
        if p.is_dir():
            files += sorted(p.rglob("*.xml"))
        elif p.is_file():
            files.append(p)
        else:
            print(f"不存在：{p}")
            return 2
    if not files:
        print("没有 .xml")
        return 2

    print(f"schema：{schemas_dir}")
    print(f"可用于校验的元素：{len(unique)} 个（多义跳过 {len(ambiguous)} 个，"
          f"带命名空间的 xsd {len(ns_xsds)} 个不参与）")

    cache: dict = {}
    all_sigs: dict[str, list[str]] = {}
    total_hits = total_ok = 0
    bad_files = 0
    for f in files:
        hits, ok, problems = check_file(f, unique, cache, schemas_dir, args.max_err)
        total_hits += hits
        total_ok += ok
        sigs = sorted({p[0] for p in problems})
        for s in sigs:
            all_sigs.setdefault(s, []).append(f.as_posix())
        flag = "OK " if not problems else "!! "
        print(f"{flag}{f.as_posix()}  元素 {hits}，通过 {ok}，失配 {len(problems)}")
        if problems:
            bad_files += 1
            for sig, name, msg in problems[: args.max_err]:
                print(f"     <{name}>  {msg}")
            if len(problems) > args.max_err:
                print(f"     ……另有 {len(problems) - args.max_err} 条")

    baseline = None
    if args.baseline:
        bp = Path(args.baseline)
        if bp.exists():
            try:
                baseline = set(json.loads(bp.read_text(encoding="utf-8")).get("signatures", []))
            except (OSError, json.JSONDecodeError):
                baseline = None
        new = sorted(s for s in all_sigs if baseline is None or s not in baseline)
        print()
        if baseline is None:
            print(f"基线不存在，写入 {bp}（{len(all_sigs)} 条签名）")
            bp.parent.mkdir(parents=True, exist_ok=True)
            bp.write_text(json.dumps({"signatures": sorted(all_sigs)}, ensure_ascii=False,
                                     indent=2, sort_keys=True) + "\n", encoding="utf-8")
            new = []
        else:
            print(f"基线 {len(baseline)} 条，本次 {len(all_sigs)} 条，新增 {len(new)} 条")
            for s in new[: args.max_err]:
                print(f"   + {s}   ({all_sigs[s][0]})")
        return 1 if new else 0

    if args.json:
        print(json.dumps({"files": len(files), "hits": total_hits, "ok": total_ok,
                          "bad_files": bad_files, "signatures": len(all_sigs)},
                         ensure_ascii=False, indent=2))
    print()
    print(f"合计：{len(files)} 个文件，元素 {total_hits}，通过 {total_ok}，"
          f"异常签名 {len(all_sigs)} 种")
    if args.strict and bad_files:
        return 1
    print("（默认模式：失配按已知版本噪声处理，退出码 0；--strict 可当门禁）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
