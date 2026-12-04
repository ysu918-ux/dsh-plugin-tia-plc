# -*- coding: utf-8 -*-
"""按一份声明式 spec，一条命令把工程从文本重建出来（T033）。

为什么要它：
  我们的真实资产是 `src/*.scl` + `vci` 导出的文本树 + 归档 `.zap`，工程文件夹本身是"可再生的"。
  但以前"重建"是散在几个脚本里的手工串（复制工程 → 删块 → 删源 → 重导 → 多轮生成 → 编译），
  少一步就得到"编译 0 error 但块没更新"那种假绿色。这里把它固化成一条命令 + 一份 json。

用法：
  python tools/scl/rebuild.py --spec work/motion_sim/project.spec.json
  python tools/scl/rebuild.py --spec ... --out work/_rebuild/try1 --keep

spec 里路径相对 spec 文件本身，所以 spec 可以跟着源码走。

spec 结构（示例见 work/motion_sim/project.spec.json）：
  {
    "name": "SimBench",
    "template": "../../tia/SimBench",              // 可省；省了就新建工程 + 加设备
    "device": {"name": "PLC_1", "mlfb": "6ES7214-AH50-0XB0", "version": "V4.1"},
    "sources": ["src"],                            // 目录或单文件，递归找 *.scl
    "tagTables": [],                               // 可选：TagTable_*.xml
    "types": [],                                   // 可选：Type_*.xml
    "compile": true
  }
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent
for _p in (_HERE, _HERE.parent, _HERE.parent.parent):
    if (_p / "tia_paths.py").is_file():
        sys.path.insert(0, str(_p))
        break
else:
    sys.path.insert(0, str(_HERE))
from tia_paths import bridge_root  # noqa: E402
for _p in (Path(__file__).resolve().parent, Path(bridge_root()) / "tools" / "openness"):
    if _p.is_dir():
        sys.path.insert(0, str(_p))

import update_blocks as U  # noqa: E402

from bc import Breadcrumb  # noqa: E402

ROOT = Path(bridge_root())                 # <bridge>：含 tools/ 与 work/ 的那层


def load_spec(path: Path) -> dict:
    spec = json.loads(path.read_text(encoding="utf-8"))
    base = path.parent

    def resolve(p: str) -> Path:
        q = Path(p)
        return q if q.is_absolute() else (base / q).resolve()

    spec["_base"] = base
    spec["_template"] = resolve(spec["template"]) if spec.get("template") else None
    spec["_sources"] = [resolve(s) for s in spec.get("sources", [])]
    spec["_tagTables"] = [resolve(s) for s in spec.get("tagTables", [])]
    spec["_types"] = [resolve(s) for s in spec.get("types", [])]
    return spec


def collect_sources(paths: list[Path]) -> list[Path]:
    out: list[Path] = []
    for p in paths:
        if p.is_dir():
            out += sorted(p.glob("*.scl"))
        elif p.suffix.lower() == ".scl" and p.exists():
            out.append(p)
        else:
            print(f"  ! 跳过（不是目录也不是 .scl）：{p}")
    seen, uniq = set(), []
    for f in out:
        if f.name not in seen:
            seen.add(f.name)
            uniq.append(f)
        else:
            # 同名不同目录会被静默丢掉，重建结果缺块却可能照样报 0 error（2026-11-30 修）
            print(f"  ! 跳过同名源（重名会覆盖成同一块）：{f}（已收 {[u for u in uniq if u.name == f.name][0]}）")
    return uniq


def find_project_file(folder: Path) -> Path | None:
    """找目录下的 .ap21/.ap19… （后缀 3 位以后是数字）。"""
    for c in sorted(folder.glob("*.ap*")):
        if c.is_file() and c.suffix[3:].isdigit():
            return c
    return None


def prepare(spec: dict, out_dir: Path, keep: bool) -> Path:
    """把工程准备好（复制模板），返回 .ap* 路径。"""
    tpl = spec["_template"]
    if tpl is None:
        raise SystemExit("spec 里没有 template：从零建工程还要加设备 + 硬件编译，"
                         "而 G2 从零建这一步编译会卡在权限上（见 references/tooling.md）")
    if not tpl.exists():
        raise SystemExit(f"模板目录不存在：{tpl}")

    proj = find_project_file(tpl)
    if proj is None:                       # template 可能指到工程的上一级
        for sub in sorted(p for p in tpl.iterdir() if p.is_dir()):
            if find_project_file(sub):
                proj = find_project_file(sub)
                break
    if proj is None:
        raise SystemExit(f"模板里找不到 .ap* 工程文件：{tpl}")

    src_dir = proj.parent
    dest = out_dir / src_dir.name
    if dest.exists() and not keep:
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src_dir, dest, dirs_exist_ok=True)
    print(f"工程副本：{dest}")
    target = find_project_file(dest)
    if target is None:
        raise SystemExit(f"复制后找不到工程文件：{dest}")
    return target


def plan_blocks(files: list[Path]) -> list[tuple[Path, list]]:
    plans = []
    for f in files:
        bs = U.blocks_in_file(f)
        if not bs:
            print(f"  ! {f.name} 里没解析到块，跳过")
            continue
        plans.append((f, bs))
    return plans


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", required=True)
    ap.add_argument("--out", default=None, help="输出目录（默认 work/_rebuild/<name>_<时间>）")
    ap.add_argument("--keep", action="store_true", help="输出目录已存在时不删")
    ap.add_argument("--no-compile", action="store_true")
    ap.add_argument("--max-compile", type=int, default=5)
    ap.add_argument("--timeout", type=float, default=300.0)
    args = ap.parse_args()

    spec_path = Path(args.spec).resolve()
    if not spec_path.exists():
        print(f"spec 不存在：{spec_path}")
        return 1
    spec = load_spec(spec_path)
    _unit = spec.get("unit")
    files = collect_sources(spec["_sources"])
    if not files:
        print("spec 里没有可导入的 .scl")
        return 1

    name = spec.get("name") or spec_path.stem
    out_dir = Path(args.out).resolve() if args.out else (
        ROOT / "work" / "_rebuild" / f"{name}_{time.strftime('%Y%m%d-%H%M%S')}")
    print(f"spec：{spec_path}")
    print(f"工程名：{name}；源文件：{len(files)} 个 → {out_dir}")

    project = prepare(spec, out_dir, args.keep)
    print(f"工程：{project}")

    mods = U.load_openness()
    from System.IO import FileInfo
    from Siemens.Engineering import ImportOptions

    bc = Breadcrumb(watchdog=args.timeout)
    tia = None
    rc = 0
    hashes: dict[str, str] = {}
    proj = None
    try:
        with bc.step("new TiaPortal"):
            tia = mods["TiaPortal"](mods["TiaPortalMode"].WithoutUserInterface)
        with bc.step("Projects.Open"):
            proj = tia.Projects.Open(FileInfo(str(project)))
        plc = U.find_plc(proj, spec.get("device", {}).get("name", "PLC_1"))
        print(f"PLC：{plc.Name}")

        plans = plan_blocks(files)

        # 1) 删块（按类型倒序）+ 删源
        for _f, bs in plans:
            for kind in U.ORDER_DELETE:
                for k, nm in bs:
                    if k == kind:
                        U.delete_block(plc, nm, False)
        for f, _bs in plans:
            U.delete_source(plc, f.stem, False, wait=0.2)
            U.delete_source(plc, f.name, False, wait=0.2)

        # 2) 导入
        imported = 0
        for f, _bs in plans:
            last = None
            for _ in range(3):
                try:
                    _grp = U.source_group_for(plc, _unit, f.name)
                    _grp.ExternalSources.CreateFromFile(f.name, str(f))
                    imported += 1
                    last = None
                    break
                except Exception as e:  # noqa: BLE001
                    last = e
                    time.sleep(1.0)
            if last is not None:
                print(f"  ! 导入 {f.name} 失败：{str(last).splitlines()[0][:140]}")
                rc = 1
        print(f"已导入外部源：{imported}/{len(plans)}")

        # 3) 生成（FB 之间有多背景依赖，多轮重试）
        idx = {k: i for i, k in enumerate(U.ORDER_GEN)}
        pending = sorted(plans, key=lambda fb: min(idx.get(k, 9) for k, _ in fb[1]))
        for _pass in range(len(pending) + 1):
            still, progress = [], False
            for f, bs in pending:
                s = U.find_source(plc, f.name)
                if s is None:
                    continue
                try:
                    s.GenerateBlocksFromSource()
                    progress = True
                except Exception as e:  # noqa: BLE001
                    still.append((f, bs, e))
            pending = still          # 保持 3 元组 (文件, 块表, 异常)，下面按 3 元组解包
            if not pending or not progress:
                break
        if pending:
            for f, _bs, e in pending:
                print(f"  ! 生成 {f.name} 失败：{str(e).splitlines()[0][:140]}")
            rc = 1

        # 4) 可选：UDT / 变量表
        for t in spec["_types"]:
            try:
                plc.TypeGroup.Types.Import(FileInfo(str(t)), ImportOptions.Override)
                print(f"  UDT：{t.name}")
            except Exception as e:  # noqa: BLE001
                print(f"  ! 导入 UDT {t.name} 失败：{str(e).splitlines()[0][:120]}")
                rc = 1
        for t in spec["_tagTables"]:
            try:
                plc.TagTableGroup.TagTables.Import(FileInfo(str(t)), ImportOptions.Override)
                print(f"  变量表：{t.name}")
            except Exception as e:  # noqa: BLE001
                print(f"  ! 导入变量表 {t.name} 失败：{str(e).splitlines()[0][:120]}")
                rc = 1

        # 5) 编译
        nerr = 0
        compiled = False
        if not args.no_compile and spec.get("compile", True):
            compiled = True
            for attempt in range(1, max(1, args.max_compile) + 1):
                with bc.step("Compile"):
                    _state, nerr = U.compile_plc(plc, mods["ICompilable"])
                print(f"  编译第 {attempt} 次：error {nerr}")
                if nerr == 0:
                    break
                time.sleep(1.5)
            if nerr:
                print(f"  ! 编译仍有 {nerr} 个 error")
                rc = 1

        # 6) 记录每块哈希（下次可对比）
        for _f, bs in plans:
            for _k, nm in bs:
                b = U.find_block(plc, nm)
                if b is not None:
                    try:
                        h = U.block_hash(b)
                        if h:
                            hashes[nm] = h
                    except Exception:  # noqa: BLE001
                        pass

        proj.Save()
        print("工程已保存")
    finally:
        try:
            if tia is not None:
                if proj is not None:
                    proj.Close()
                tia.Dispose()
        except Exception:  # noqa: BLE001
            pass
        if bc.watchdog is not None:
            bc.watchdog.close()

    record = {
        "spec": str(spec_path),
        "name": name,
        "when": time.strftime("%Y-%m-%d %H:%M:%S"),
        "project": str(project),
        "sources": [str(f) for f in files],
        "blocks": len(hashes),
        "hashes": hashes,
        "rc": rc,
        "errors": nerr,
        "compiled": compiled,
    }
    rec = Path(out_dir) / "build.json"
    rec.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"记录：{rec}")
    print("结论：" + ("重建成功（编译 0 error）" if rc == 0 and compiled
                     else ("重建完成但**没编译**（--no-compile / spec.compile=false）："
                           "这不是\"编译 0 error\"的证据，请自己跑一次 CompileSoftware") if rc == 0
                     else "重建有问题，见上面的 ! 行"))
    return rc


if __name__ == "__main__":
    sys.exit(main())
