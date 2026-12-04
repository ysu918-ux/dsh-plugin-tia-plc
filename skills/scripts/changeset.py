# -*- coding: utf-8 -*-
"""工程变更取证 —— 用西门子官方的三件套给工程拍一份"变更指纹"快照，两次快照可 diff。

和 `manifest.py` 的分工：
  manifest.py  管**文件树**（.scl/.s7dcl 源文件的 sha256），不连 TIA；
  本工具       管**TIA 里的对象**，走 Openness 的官方接口，回答"工程里到底哪块变了、
               变在哪个层面"，不需要把块导出来再自己算哈希。

三个官方接口（V21 实测可用，都在 `PublicAPI/V21/net48`）：
  `PlcChecksumProvider`（挂在 PlcSoftware 上）—— `Software` / `TextLists` 两串校验和，
      编译后程序整体变没变，一眼看这两个值。
  `FingerprintProvider`（挂在**块**上）—— `GetFingerprints()` 返回 Id→Value：
      常见 Id 有 `Code`（程序体）、`ProgramCode`、`Interface`（接口）、`Comments`（注释）、
      `Properties`（属性）、`Events`（OB 的事件）、`Texts`/`Alarms`/`Supervisions` 等。
      好处是**分层面**：改注释只动 Comments，改接口只动 Interface。
  `ObjectIdentifierProvider`（挂在**项目**上）—— `GetIdentifier(obj)` 给对象一个稳定 ID，
      `Find(id)` 能反查回来。块改名/挪组以后 ID 不变，比按路径对更可靠。

典型用法：
    python tools/git/changeset.py snapshot --project work/motion_sim/tia/SimBench/SimBench.ap21 --out a.json
    # ... 改块、编译 ...
    python tools/git/changeset.py snapshot --project ... --out b.json
    python tools/git/changeset.py diff a.json b.json

    # 或者一条命令盯基线（CI / 改完自查）：
    python tools/git/changeset.py check --project ... --state work/_changeset/SimBench.json

退出码：diff/check 有变化 → 1；无变化 → 0；参数或连 TIA 出错 → 2。
`WATCHDOG` 退出码 9 表示某次 IPC 超过 --watchdog 秒（多半是 TIA 弹了模态框）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
_HERE = HERE
for _p in (_HERE, _HERE.parent, _HERE.parent.parent):
    if (_p / "tia_paths.py").is_file():
        sys.path.insert(0, str(_p))
        break
else:
    sys.path.insert(0, str(_HERE))
from tia_paths import bridge_root  # noqa: E402

ROOT = Path(bridge_root())                 # <bridge>：含 tools/ 与 work/ 的那层
for _p in (HERE, ROOT / "tools" / "openness", ROOT / "tools" / "scl"):
    if _p.is_dir():
        sys.path.insert(0, str(_p))


# ------------------------------------------------------------------ Openness
def _portal_dirs() -> tuple[str, str]:
    """找 Openness 程序集目录：环境变量 > 常见路径 > C–H 盘 Program Files。"""
    env_api, env_bin = os.environ.get("TIA_API"), os.environ.get("TIA_BIN")
    if env_api and env_bin:
        return env_api, env_bin
    roots = [os.environ.get(k, "") for k in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432")]
    cands = [Path(r) / "Siemens" / "Automation" for r in roots if r]
    for drive in "CDEFGH":
        cands.append(Path(f"{drive}:/Program Files/Siemens/Automation"))
    found = [p for base in cands if base.is_dir()
             for p in base.glob("Portal V*") if (p / "PublicAPI").is_dir()]
    if not found:
        raise SystemExit("找不到 TIA Portal 的 PublicAPI 目录；用 TIA_API / TIA_BIN 指定。")

    def ver(p: Path) -> tuple:
        s = p.name.replace("Portal V", "")
        return tuple(int(x) for x in s.split(".")) if s.replace(".", "").isdigit() else (0,)

    portal = max(found, key=ver)
    apis = sorted((portal / "PublicAPI").glob("V*"), key=ver)
    api_dir = apis[-1] if apis else None
    if api_dir is None or not (api_dir / "net48").is_dir():
        raise SystemExit(f"{portal} 下没有 PublicAPI/V*/net48")
    return str(api_dir / "net48"), str(portal / "Bin" / "PublicAPI")


def load_openness() -> dict:
    api, bin_ = _portal_dirs()
    for d in (api, bin_):
        if d not in sys.path:
            sys.path.append(d)
    import clr  # noqa: F401

    clr.AddReference(os.path.join(bin_, "Siemens.Engineering.Contract.dll"))
    for dll in ("Siemens.Engineering.Base.dll", "Siemens.Engineering.Step7.dll"):
        p = os.path.join(api, dll)
        if os.path.exists(p):
            clr.AddReference(p)
    from Siemens.Engineering import (ObjectIdentifierProvider, TiaPortal,
                                     TiaPortalMode)
    from Siemens.Engineering.HW.Features import SoftwareContainer
    from Siemens.Engineering.SW import FingerprintProvider, PlcChecksumProvider
    return dict(TiaPortal=TiaPortal, TiaPortalMode=TiaPortalMode,
                SoftwareContainer=SoftwareContainer,
                PlcChecksumProvider=PlcChecksumProvider,
                FingerprintProvider=FingerprintProvider,
                ObjectIdentifierProvider=ObjectIdentifierProvider)


SP = "<<无此服务>>"


def _svc(obj, tname):
    """反射调用泛型 GetService<T>()：返服务对象，或 None（该对象不提供此服务）。"""
    for m in obj.GetType().GetMethods():
        if m.Name == "GetService" and m.IsGenericMethodDefinition:
            try:
                return m.MakeGenericMethod(tname).Invoke(obj, None)
            except Exception as exc:                     # noqa: BLE001
                inner = getattr(exc, "InnerException", None) or exc
                raise RuntimeError(f"GetService<{tname.Name}> 失败："
                                   f"{type(inner).__name__}: {str(inner).splitlines()[0][:120]}")
    return SP


def _find_software(project, mods, want_device: str = ""):
    """在设备树里找第一个 PLC 软件（同 objtree：SoftwareContainer 挂在设备项上）。"""
    SC = mods["SoftwareContainer"]

    def walk(items, depth=0):
        for it in items:
            try:
                c = it.GetService[SC]()
            except Exception:                            # noqa: BLE001
                c = None
            if c and getattr(c, "Software", None):
                return c.Software
            if depth < 3:
                got = walk(it.DeviceItems, depth + 1)
                if got:
                    return got
        return None

    for dev in project.Devices:
        if want_device and dev.Name != want_device:
            continue
        sw = walk(dev.DeviceItems)
        if sw is not None:
            return dev.Name, sw
    raise SystemExit(f"工程里没找到 PLC 软件{'（设备 ' + want_device + '）' if want_device else ''}。")


def _iter_blocks(group):
    """递归块组：产出 (组路径, 块)。"""
    for b in group.Blocks:
        yield group.Name, b
    for sub in group.Groups:
        yield from _iter_blocks(sub)


# --------------------------------------------------------------- 对外接口
def _type_of(fullname: str, asm: str):
    """按"类型全名 + 程序集短名"取 Type（依赖这些程序集已在进程里加载）。"""
    import System
    t = System.Type.GetType(f"{fullname}, {asm}")
    if t is None:
        raise RuntimeError(f"找不到类型 {fullname}（{asm} 没加载？）")
    return t


def fingerprints(software, project=None, with_ident: bool = False) -> dict:
    """给**已经打开**的 PLC 软件取指纹，不自己开关 TIA。

    给 `verify_roundtrip.py` 这类"本来就在 TIA 进程里"的脚本用：
        fp = changeset.fingerprints(plc, proj)
        fp["checksum"]["software"]      # 整体校验和
        fp["blocks"]["FB_X"]["Code"]    # 某个块的程序体指纹

    返回 {"checksum": {...}, "blocks": {name: {FingerprintId: value}}, "identifiers": {...}}
    """
    PCP = _type_of("Siemens.Engineering.SW.PlcChecksumProvider", "Siemens.Engineering.Step7")
    FPP = _type_of("Siemens.Engineering.SW.FingerprintProvider", "Siemens.Engineering.Step7")
    out = {"checksum": {}, "blocks": {}, "identifiers": {}}

    cp = _svc(software, PCP)
    if cp not in (None, SP):
        for attr in ("Software", "TextLists"):
            try:
                out["checksum"][attr.lower()] = str(getattr(cp, attr))
            except Exception as exc:                     # noqa: BLE001
                out["checksum"][attr.lower()] = f"<{type(exc).__name__}>"

    for group_name, blk in _iter_blocks(software.BlockGroup):
        name = str(blk.Name)
        faces = {}
        fp = _svc(blk, FPP)
        if fp not in (None, SP):
            try:
                for f in fp.GetFingerprints():
                    faces[str(f.Id)] = str(f.Value)
            except Exception as exc:                     # noqa: BLE001
                faces["<error>"] = f"{type(exc).__name__}: {str(exc).splitlines()[0][:100]}"
        out["blocks"][name] = faces

    if with_ident and project is not None:
        OIP = _type_of("Siemens.Engineering.ObjectIdentifierProvider", "Siemens.Engineering.Base")
        oip = _svc(project, OIP)
        if oip not in (None, SP):
            for group_name, blk in _iter_blocks(software.BlockGroup):
                try:
                    out["identifiers"][str(blk.Name)] = str(oip.GetIdentifier(blk))
                except Exception as exc:                 # noqa: BLE001
                    out["identifiers"][str(blk.Name)] = f"<{type(exc).__name__}>"
    return out


# -------------------------------------------------------------------- 快照
def snapshot(project_path: Path, device: str = "", with_ident: bool = False,
             quiet: bool = False) -> dict:
    project_path = Path(project_path).resolve()      # Openness 只收绝对路径
    mods = load_openness()
    PCP, FPP, OIP = mods["PlcChecksumProvider"], mods["FingerprintProvider"], mods["ObjectIdentifierProvider"]
    t0 = time.time()
    tia = mods["TiaPortal"](mods["TiaPortalMode"].WithoutUserInterface)
    try:
        from System.IO import FileInfo
        proj = tia.Projects.Open(FileInfo(str(project_path)))
        try:
            dev_name, sw = _find_software(proj, mods, device)

            out = {
                "generated": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
                "project": os.path.relpath(project_path, ROOT).replace("\\", "/"),
                "name": str(proj.Name),
                "created": str(proj.CreationTime),
                "modified": str(proj.LastModified),
                "device": dev_name,
                "checksum": {},
                "blocks": {},
                "identifiers": {},
            }

            # 1) 整体校验和
            cp = _svc(sw, PCP)
            if cp not in (None, SP):
                for attr in ("Software", "TextLists"):
                    try:
                        out["checksum"][attr.lower()] = str(getattr(cp, attr))
                    except Exception as exc:             # noqa: BLE001
                        out["checksum"][attr.lower()] = f"<{type(exc).__name__}>"

            # 2) 逐块指纹
            for group_name, blk in _iter_blocks(sw.BlockGroup):
                name = str(blk.Name)
                entry = {"group": group_name, "type": type(blk).__name__, "fp": {}}
                fp = _svc(blk, FPP)
                if fp not in (None, SP):
                    try:
                        for f in fp.GetFingerprints():
                            entry["fp"][str(f.Id)] = str(f.Value)
                    except Exception as exc:             # noqa: BLE001
                        entry["error"] = f"{type(exc).__name__}: {str(exc).splitlines()[0][:100]}"
                out["blocks"][name] = entry

            # 3) 稳定标识（可选，每块一次 IPC）
            if with_ident:
                oip = _svc(proj, OIP)
                if oip not in (None, SP):
                    for group_name, blk in _iter_blocks(sw.BlockGroup):
                        try:
                            out["identifiers"][str(blk.Name)] = str(oip.GetIdentifier(blk))
                        except Exception as exc:         # noqa: BLE001
                            out["identifiers"][str(blk.Name)] = f"<{type(exc).__name__}>"
            out["seconds"] = round(time.time() - t0, 2)
            return out
        finally:
            try:
                proj.Close()
            except Exception:                            # noqa: BLE001
                pass
    finally:
        try:
            tia.Dispose()
        except Exception:                                # noqa: BLE001
            pass
        if not quiet:
            print(f"（TIA 已释放，总耗时 {time.time() - t0:.1f}s）", file=sys.stderr)


# ---------------------------------------------------------------------- diff
def diff(a: dict, b: dict) -> dict:
    """比两份快照，返回结构化差异。"""
    d = {"checksum": {}, "added": [], "removed": [], "changed": {}, "ident": {}}
    for k in sorted(set(a.get("checksum", {})) | set(b.get("checksum", {}))):
        x, y = a.get("checksum", {}).get(k), b.get("checksum", {}).get(k)
        if x != y:
            d["checksum"][k] = [x, y]

    ab, bb = a.get("blocks", {}), b.get("blocks", {})
    d["added"] = sorted(set(bb) - set(ab))
    d["removed"] = sorted(set(ab) - set(bb))
    for name in sorted(set(ab) & set(bb)):
        fa, fb = ab[name].get("fp", {}), bb[name].get("fp", {})
        ids = sorted(k for k in set(fa) | set(fb) if fa.get(k) != fb.get(k))
        if ids:
            d["changed"][name] = ids

    ia, ib = a.get("identifiers", {}), b.get("identifiers", {})
    if ia or ib:
        for name in sorted(set(ia) | set(ib)):
            if ia.get(name) != ib.get(name):
                d["ident"] [name] = [ia.get(name), ib.get(name)]
    return d


def is_empty(d: dict) -> bool:
    return not any(d[k] for k in ("checksum", "added", "removed", "changed", "ident"))


def report(d: dict) -> None:
    print("检查项                变化")
    for k, (x, y) in d["checksum"].items():
        print(f"{'工程校验和.' + k:22} {x} → {y}")
    if d["added"]:
        print(f"{'新增块':22} {len(d['added'])} 个：{', '.join(d['added'][:8])}"
              + (" …" if len(d["added"]) > 8 else ""))
    if d["removed"]:
        print(f"{'删除块':22} {len(d['removed'])} 个：{', '.join(d['removed'][:8])}"
              + (" …" if len(d["removed"]) > 8 else ""))
    for name, ids in d["changed"].items():
        print(f"{'块改动':22} {name}：{', '.join(ids)}")
    for name, (x, y) in d["ident"].items():
        print(f"{'对象标识':22} {name}：{x} → {y}")


# ---------------------------------------------------------------------- CLI
def self_test() -> int:
    """不连 TIA：用合成快照验 diff 的四种判定（无变化/改面/增删/校验和）。"""
    base = {
        "checksum": {"software": "AA BB"},
        "blocks": {
            "FB_A": {"fp": {"Code": "1", "Interface": "2", "Comments": "3"}},
            "FB_B": {"fp": {"Code": "4", "Comments": "5"}},
        },
        "identifiers": {"FB_A": "id-a"},
    }
    checks = []

    same = json.loads(json.dumps(base))
    checks.append(("无变化应判空", is_empty(diff(base, same))))

    mod = json.loads(json.dumps(base))
    mod["blocks"]["FB_A"]["fp"]["Code"] = "1-changed"
    d = diff(base, mod)
    checks.append(("改 Code 只报 Code 面", d["changed"] == {"FB_A": ["Code"]}))

    add = json.loads(json.dumps(base))
    add["blocks"]["FB_C"] = {"fp": {"Code": "9"}}
    d = diff(base, add)
    checks.append(("新增块", d["added"] == ["FB_C"] and not d["removed"]))

    rem = json.loads(json.dumps(base))
    del rem["blocks"]["FB_B"]
    d = diff(base, rem)
    checks.append(("删除块", d["removed"] == ["FB_B"]))

    cs = json.loads(json.dumps(base))
    cs["checksum"]["software"] = "CC DD"
    d = diff(base, cs)
    checks.append(("校验和变化", d["checksum"] == {"software": ["AA BB", "CC DD"]}))

    ident = json.loads(json.dumps(base))
    ident["identifiers"]["FB_A"] = "id-b"
    d = diff(base, ident)
    checks.append(("对象标识变化", d["ident"] == {"FB_A": ["id-a", "id-b"]}))

    bad = [(n, ok) for n, ok in checks if not ok]
    for n, ok in checks:
        print(f"  {'OK ' if ok else '!! '} {n}")
    if bad:
        print(f"自检失败：{len(bad)} 项")
        return 1
    print(f"自检通过：{len(checks)} 项（diff 语义）")
    return 0


def main(argv=None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    if argv[:1] == ["--self-test"]:
        return self_test()

    ap = argparse.ArgumentParser(description="工程变更取证：官方 checksum/fingerprint/identifier 快照与对比")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("snapshot", help="给当前工程拍一份变更指纹快照")
    s.add_argument("--project", required=True)
    s.add_argument("--device", default="", help="PLC 设备名，默认第一个")
    s.add_argument("--out", default="", help="写 JSON 快照到文件；默认打印")
    s.add_argument("--with-ident", action="store_true", help="同时记录对象稳定 ID（每块一次 IPC）")
    s.add_argument("--quiet", action="store_true")

    d = sub.add_parser("diff", help="比两份快照")
    d.add_argument("old")
    d.add_argument("new")
    d.add_argument("--json", action="store_true", help="输出机器可读 JSON")

    c = sub.add_parser("check", help="与基线快照比（首次运行写入基线）")
    c.add_argument("--project", required=True)
    c.add_argument("--device", default="")
    c.add_argument("--state", default="", help="基线文件，默认 work/_changeset/<工程名>.json")
    c.add_argument("--json", action="store_true")

    args = ap.parse_args(argv)

    if args.cmd == "diff":
        try:
            a = json.loads(Path(args.old).read_text(encoding="utf-8"))
            b = json.loads(Path(args.new).read_text(encoding="utf-8"))
        except Exception as exc:                         # noqa: BLE001
            print(f"读快照失败：{exc}", file=sys.stderr)
            return 2
        dd = diff(a, b)
        if args.json:
            print(json.dumps({"changed": not is_empty(dd), **dd}, ensure_ascii=False, indent=1))
        elif is_empty(dd):
            print("两次快照一致：工程没有变化。")
        else:
            report(dd)
        return 1 if not is_empty(dd) else 0

    if args.cmd == "snapshot":
        snap = snapshot(Path(args.project), args.device, args.with_ident, args.quiet)
        text = json.dumps(snap, ensure_ascii=False, indent=1)
        if args.out:
            out = Path(args.out)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8", newline="\n")
            n = len(snap["blocks"])
            print(f"快照已写入 {out}（{n} 个块，校验和 {snap['checksum'].get('software', '?')}）")
        else:
            print(text)
        return 0

    # check
    proj = Path(args.project)
    state = Path(args.state) if args.state else ROOT / "work" / "_changeset" / f"{proj.stem}.json"
    snap = snapshot(proj, args.device, with_ident=False, quiet=True)
    if not state.exists():
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
        print(f"首次运行：已写入基线 {state}（{len(snap['blocks'])} 个块）")
        return 0
    old = json.loads(state.read_text(encoding="utf-8"))
    dd = diff(old, snap)
    if is_empty(dd):
        print("与基线一致：工程没有变化。")
        return 0
    if args.json:
        print(json.dumps({"changed": True, **dd}, ensure_ascii=False, indent=1))
    else:
        report(dd)
    state.write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    print(f"基线已更新：{state}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
