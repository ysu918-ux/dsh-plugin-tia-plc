# -*- coding: utf-8 -*-
"""用 TIA 的 VCI（Version Control Interface）把工程映射成"每块一个文本文件"，配 git diff 看改动。

为什么不用 ExportAsDocuments 逐块导：
  VCI 会建立 **workspace**，把工程对象与目录里的文件建立**持久映射**（MappedObject），
  以后 `Synchronize()` 能双向对齐，`GetStatus()` 还能告诉你哪块被改过（Unequal）。
  我们只用它的"导出 + 状态"这一半（写回 TIA 的事仍交给 update_blocks.py / TIA 本身）。

用法：
  python vci_export.py --project <ap21> --device PLC_1 [--root D:/.../work/motion_sim/vci]
                       [--name SimBench] [--list-formats] [--no-commit] [--force-format SimaticML]

产物：<root>/<块分组路径>/<块名>.<ext>，外加 git 仓库（首次自动 init + 写 .gitattributes）。
之后看改动：`git -C <root> diff` / `git -C <root> log --stat -1`。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import tempfile
import time
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scl"))

from update_blocks import all_block_groups, find_plc, load_openness  # noqa: E402


def _bc(watchdog: float = 0.0):
    """面包屑 + 看门狗（可选）：见 tools/openness/bc.py。"""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "openness"))
        from bc import Breadcrumb
        return Breadcrumb(watchdog=watchdog)
    except Exception:  # noqa: BLE001
        class _Null:
            def before(self, *a, **k): pass
            def returned(self, *a, **k): pass
            def step(self, *a, **k):
                import contextlib
                return contextlib.nullcontext()
        return _Null()


# ---------------------------------------------------------------- tia.json 格式锁
def load_manifest(arg: str, proj_path: Path | None) -> tuple[dict | None, Path | None]:
    """找并读 `tia.json`（项目级导出格式锁）。

    查找顺序：显式 --manifest → 当前目录 → 工程所在目录 → 工程上一级。
    找不到不是错：没有清单就退回原来的"按块支持格式挑"，只是会提示一句。
    """
    cands: list[Path] = []
    if arg:
        cands.append(Path(arg))
    else:
        cands.append(Path("tia.json"))
        if proj_path is not None:
            cands += [proj_path.parent / "tia.json", proj_path.parent.parent / "tia.json"]
    for c in cands:
        if c.is_file():
            try:
                return json.loads(c.read_text(encoding="utf-8-sig")), c
            except Exception as e:  # noqa: BLE001
                print(f"  ! {c} 读不了（{type(e).__name__}），按无清单处理")
                return None, c
    return None, None


def block_kind(block) -> str:
    """块对象 → tia.json 里 exportFormats 的键（SCL / LAD / DB）。"""
    tn = type(block).__name__.lower()
    if "data" in tn or tn.endswith("db"):
        return "DB"
    return "SCL"        # SCL 与 LAD 在默认清单里同值（都是 SimaticSD），不必细分


def pick_locked(fmts: list[str], want: str | None) -> str | None:
    """按清单挑格式：清单要 SimaticSD 就只认 SD；挑不到返回 None（=格式漂移）。"""
    if not want:
        return None
    want_l = want.lower()
    for f in fmts:
        if str(f).lower() == want_l:
            return f
    if "sd" in want_l:
        for f in fmts:
            if "simaticsd" in str(f).lower():
                return f
    return None


def self_test() -> int:
    """离线自测：清单查找 / 格式挑法 / 块分类（不碰 TIA，不需要 Openness）。"""
    with tempfile.TemporaryDirectory(prefix="vci-mf-") as td:
        d = Path(td)
        (d / "proj").mkdir()
        (d / "proj" / "demo.ap21").write_text("x", encoding="utf-8")
        mf = d / "tia.json"
        mf.write_text(json.dumps({
            "tiaMajorVersion": 21,
            "exportFormats": {"SCL": "SimaticSD", "DB": "SimaticSD",
                              "UDT": "SimaticSD", "TagTable": "SimaticML"},
            "project": "proj/demo.ap21",
        }, ensure_ascii=False), encoding="utf-8")

        data, path = load_manifest(str(mf), None)
        assert data and path and path == mf, "显式 --manifest 必须能读出来"
        assert (data.get("project") or "") == "proj/demo.ap21"
        assert load_manifest("", d / "proj" / "demo.ap21")[1] == mf, "应沿工程目录找到 tia.json"
        assert load_manifest(str(d / "nope.json"), None)[0] is None, "不存在的清单要当没有"

        fmts = ["SimaticSD", "SimaticML"]
        assert pick_locked(fmts, "SimaticSD") == "SimaticSD"
        assert pick_locked(fmts, "simaticsd") == "SimaticSD"
        assert pick_locked(["SimaticML"], "SimaticSD") is None, "挑不到要返回 None（算漂移）"
        assert pick_locked(fmts, None) is None

        class GlobalDB:            # 模拟 pythonnet 的块类型名
            pass

        class FunctionBlock:
            pass

        assert block_kind(GlobalDB()) == "DB"
        assert block_kind(FunctionBlock()) == "SCL"
    print("[self-test] vci_export tia.json 格式锁 -> OK")
    return 0


def walk_groups(system_group, prefix=""):
    """产出 (group, 相对路径字符串)。"""
    yield system_group, prefix
    for g in system_group.Groups:
        sub = f"{prefix}{g.Name}/"
        yield from walk_groups(g, sub)


def pick_format(formats):
    """优先纯文本格式：SimaticSD(.s7dcl) > 其它含 SD/text 的 > SimaticML > 第一个。"""
    names = [str(f) for f in formats]
    print(f"    支持格式: {', '.join(names) or '(空)'}")
    for want in ("SCL", "SimaticSD", "SimaticSd", "SD"):
        for n in names:
            if n == want:
                return n
    for n in names:
        if "SD" in n.upper() or "TEXT" in n.upper():
            return n
    for n in names:
        if "SimaticML" in n:
            return n
    return names[0] if names else None


def git(root: Path, *args, check=False):
    return subprocess.run(["git", "-C", str(root), *args],
                          capture_output=True, text=True, check=check)


def ensure_repo(root: Path):
    if not (root / ".git").exists():
        git(root, "init", "-q")
        print(f"  git init → {root}")
    ga = root / ".gitattributes"
    if not ga.exists():
        ga.write_text("*.xml text eol=lf\n*.s7dcl text eol=lf\n*.s7res text eol=lf\n",
                      encoding="utf-8")


def _iter_tag_tables(plc):
    """递归遍历变量表分组（含组嵌套）。"""
    def walk(grp):
        for t in getattr(grp, "TagTables", []):
            yield t
        for g in getattr(grp, "Groups", []):
            yield from walk(g)
    yield from walk(plc.TagTableGroup)


def _iter_types(plc):
    """递归遍历 PLC 数据类型（UDT）分组。"""
    def walk(grp):
        for t in getattr(grp, "Types", []):
            yield t
        for g in getattr(grp, "Groups", []):
            yield from walk(g)
    yield from walk(plc.TypeGroup)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default="",
                    help="工程文件（.ap21）；不给就读 tia.json 里的 project")
    ap.add_argument("--device", default="PLC_1")
    ap.add_argument("--manifest", default="",
                    help="tia.json 路径（默认在 当前目录/工程目录/上一级 里找）")
    ap.add_argument("--strict-format", action="store_true",
                    help="清单要求的格式导不出来就失败（退出码 6），不降级成别的格式")
    ap.add_argument("--root", default=None, help="workspace 根目录（默认 <工程目录>/../../vci）")
    ap.add_argument("--name", default=None, help="workspace 名（默认取工程名）")
    ap.add_argument("--list-formats", action="store_true", help="只打印每块支持的格式，不导出")
    ap.add_argument("--sd", action="store_true",
                    help="全线 SIMATIC SD 文本（.s7dcl/.s7res），有一块不支持就失败（退出码 5）")
    ap.add_argument("--force-format", default=None, help="强制用某个格式（如 SimaticML）")
    ap.add_argument("--no-commit", action="store_true", help="只导出，不 git commit")
    ap.add_argument("--zap", action="store_true",
                    help="导出后再把整个工程归档成 .zap（硬件组态没有文本形态）")
    ap.add_argument("--zap-dir", default=None,
                    help="归档目录（默认 <工程目录>/../archive）")
    ap.add_argument("--timeout", type=float, default=300.0,
                    help="单次 Openness 调用最多等多少秒（默认 300）；超时写 WATCHDOG 并退出码 9")
    ap.add_argument("--no-tags", action="store_true",
                    help="不导出变量表与 UDT（默认导出：只导块会漏符号名）")
    ap.add_argument("--self-test", action="store_true",
                    help="离线自测（清单查找 / 格式挑法），不连 TIA")
    args = ap.parse_args()
    if args.self_test:
        return self_test()

    # 先把"导哪个工程、按什么格式导"定下来，再连 Openness ——
    # 否则没装 Openness 的机器上，连参数错了都看不出来（只看到 clr 导入失败）。
    manifest, mf_path = load_manifest(args.manifest, Path(args.project) if args.project else None)
    proj_raw = args.project or str((manifest or {}).get("project") or "")
    if not proj_raw:
        print("! 没给 --project，tia.json 里也没写 project —— 不知道要导哪个工程")
        return 2
    mf_dir = mf_path.parent if mf_path else Path.cwd()
    proj_path = Path(proj_raw)
    if not proj_path.is_absolute():
        proj_path = (mf_dir / proj_path)
    proj_path = proj_path.resolve()
    if not proj_path.exists():
        print(f"! 工程不存在：{proj_path}")
        return 2
    formats = (manifest or {}).get("exportFormats") or {}
    if manifest:
        print(f"格式锁：{mf_path}（TIA V{manifest.get('tiaMajorVersion', '?')}，"
              f"SCL={formats.get('SCL')} UDT={formats.get('UDT')} TagTable={formats.get('TagTable')}）")
    else:
        print("格式锁：没找到 tia.json —— 按每个块支持的格式挑（建议 python tia_manifest.py init 落一份）")
    drift = 0

    root = Path(args.root).resolve() if args.root else proj_path.parents[2] / "vci"
    ws_name = args.name or proj_path.stem

    O = load_openness()
    from System.IO import DirectoryInfo, FileInfo
    from Siemens.Engineering import ProjectArchivationMode
    from Siemens.Engineering.VersionControl import VersionControlInterface
    root.mkdir(parents=True, exist_ok=True)

    bc = _bc(args.timeout)          # 看门狗：TIA 弹模态框时 Openness 会永远阻塞
    with bc.step("new TiaPortal"):
        portal = O["TiaPortal"](O["TiaPortalMode"].WithoutUserInterface)
    project = None
    rc = 0
    sd_fail = False
    try:
        with bc.step("Projects.Open"):
            project = portal.Projects.Open(FileInfo(str(proj_path)))
        plc = find_plc(project, args.device)
        print(f"工程 {project.Name} / 软件 {plc.Name}")

        try:
            vci = project.GetService[VersionControlInterface]()
        except Exception:
            vci = project.GetService(VersionControlInterface)
        if vci is None:
            print("! 这个工程拿不到 VersionControlInterface（TIA 版本/许可？）")
            return 1
        print(f"VCI 可用，workspace 组：{vci.WorkspaceGroup.Name}")

        comp = vci.WorkspaceGroup.Workspaces
        # 每次都重建：复用旧 workspace 时 ExportObject 会失败
        # （工程里保存的映射已经指向这些对象，再导就报 Error when calling method 'ExportObject'）。
        ws = comp.Find(ws_name)
        if ws is not None:
            ws.Delete()
            print(f"  删掉旧 workspace {ws_name}")
        ws = comp.Create(ws_name, DirectoryInfo(str(root)))
        print(f"  新建 workspace {ws_name} → {root}")

        n_ok = n_fail = 0
        fmt_count: dict[str, int] = {}
        for grp, rel in walk_groups(plc.BlockGroup):
            for b in grp.Blocks:
                if args.list_formats:
                    fmts = list(ws.GetSupportedFileFormats(b))
                    print(f"  {rel}{b.Name} ({type(b).__name__}): {[str(f) for f in fmts]}")
                    continue
                fmts = list(ws.GetSupportedFileFormats(b))
                if args.sd:
                    fmt = next((f for f in fmts if "SimaticSD" in str(f)), None)
                    if fmt is None:
                        print(f"  ! {b.Name}: 不支持 SIMATIC SD（{fmts}）")
                        n_fail += 1
                        continue
                else:
                    fmt = args.force_format or pick_format(fmts)
                    if not args.force_format and formats:
                        kind = block_kind(b)
                        locked = pick_locked(fmts, formats.get(kind))
                        if locked is not None:
                            fmt = locked
                        else:
                            drift += 1
                            print(f"  ! 格式漂移：{b.Name}（{kind}）清单要求 "
                                  f"{formats.get(kind)}，它只支持 {[str(f) for f in fmts]}")
                if not fmt:
                    print(f"  ! {b.Name}: 没有可用格式")
                    n_fail += 1
                    continue
                sub = (root / rel)
                sub.mkdir(parents=True, exist_ok=True)
                for ext in (".s7dcl", ".s7res", ".xml", ".db", ".udt"):
                    stale = sub / (b.Name + ext)
                    if stale.exists():
                        stale.unlink()
                try:
                    # 名字叫 relativeWorkspaceDirectoryPath，实测必须给**绝对**路径，
                    # 给相对路径会报 "cannot be a relative path"。
                    ws.ExportObject(b, DirectoryInfo(str(sub)), b.Name, fmt)
                    n_ok += 1
                    fmt_count[str(fmt)] = fmt_count.get(str(fmt), 0) + 1
                except Exception as e:
                    msg = str(e).splitlines()[0][:150]
                    print(f"  ! 导出 {rel}{b.Name} 失败：{msg}")
                    n_fail += 1
        if args.list_formats:
            return 0

        # —— 变量表与 UDT（T019）：只导出块会漏掉符号名，导回来就编译不过 ——
        n_tags = n_types = 0
        if not args.no_tags:
            # 必须导出到 workspace 根目录：给子目录 ExportObject 会报
            # "Error when calling method 'ExportObject'"（实测，错误信息里没有 InnerException）
            tt_dir = root
            tt_dir.mkdir(parents=True, exist_ok=True)
            for tbl in _iter_tag_tables(plc):
                try:
                    fmts = list(ws.GetSupportedFileFormats(tbl))
                    # 变量表只有 SimaticML 一种格式（实测），别用 pick_format 挑
                    fmt = (pick_locked(fmts, formats.get("TagTable")) if formats else None) \
                        or next((f for f in fmts if str(f) == "SimaticML"),
                                fmts[0] if fmts else None)
                    if fmt is None:
                        print(f"  ! 变量表 {tbl.Name}: 没有可用格式")
                        continue
                    ws.ExportObject(tbl, DirectoryInfo(str(tt_dir)), "TagTable_" + tbl.Name, fmt)
                    n_tags += 1
                except Exception as e:  # noqa: BLE001
                    print(f"  ! 导出变量表 {tbl.Name} 失败：{str(e).splitlines()[0][:140]}")
            ty_dir = root
            for ty in _iter_types(plc):
                try:
                    fmts = list(ws.GetSupportedFileFormats(ty))
                    fmt = (pick_locked(fmts, formats.get("UDT")) if formats else None) \
                        or next((f for f in fmts if str(f) == "SimaticML"),
                                fmts[0] if fmts else None)
                    if fmt is None:
                        print(f"  ! UDT {ty.Name}: 没有可用格式")
                        continue
                    ws.ExportObject(ty, DirectoryInfo(str(ty_dir)), "Type_" + ty.Name, fmt)
                    n_types += 1
                except Exception as e:  # noqa: BLE001
                    print(f"  ! 导出 UDT {ty.Name} 失败：{str(e).splitlines()[0][:140]}")

        print(f"导出完成：块 {n_ok} 成功 / {n_fail} 失败"
              + ("" if args.no_tags else f"；变量表 {n_tags}、UDT {n_types}"))
        # --sd 承诺：有一块不支持 SIMATIC SD 就失败、退出码 5。
        # 这里只记标志，等 git/zap 都跑完再在 return 前统一裁决，避免被后续 rc=1 覆盖。
        if args.sd and n_fail > 0:
            sd_fail = True
        files = sorted(p for p in root.rglob("*") if p.is_file() and ".git" not in p.parts)
        print(f"目录里现有 {len(files)} 个文件")

        if not args.no_commit:
            ensure_repo(root)
            st = git(root, "status", "--porcelain")
            if not st.stdout.strip():
                print("  git: 没有变化，跳过 commit")
            else:
                git(root, "add", "-A")
                msg = f"VCI export {proj_path.stem} @ {args.device}"
                c = git(root, "-c", "user.name=tia-tools", "-c", "user.email=tia@local",
                        "commit", "-q", "-m", msg)
                if c.returncode != 0:
                    print(f"  ! git commit 失败：{c.stderr.strip()[:200]}")
                    rc = 1
                else:
                    stat = git(root, "--no-pager", "show", "--stat", "--oneline", "-1")
                    print(stat.stdout.strip()[:2000])
        if args.zap:
            try:
                dest = Path(args.zap_dir) if args.zap_dir else proj_path.parent.parent / "archive"
                dest = dest.resolve()
                dest.mkdir(parents=True, exist_ok=True)
                stamp = time.strftime("%Y%m%d-%H%M")
                if project.IsModified:      # 有未保存改动时 Archive 会失败
                    project.Save()
                project.Archive(DirectoryInfo(str(dest)), project.Name,
                                ProjectArchivationMode.Compressed)
                raw = dest / project.Name           # Archive 写出的文件名不带扩展名
                final = dest / f"{project.Name}_{stamp}.zap"
                if raw.exists():
                    raw.replace(final)
                print(f"  归档：{final}  {final.stat().st_size/1e6:.1f} MB")
            except Exception as e:  # noqa: BLE001
                inner = e
                while getattr(inner, "InnerException", None) is not None:
                    inner = inner.InnerException
                print(f"  ! 归档失败：{str(e).splitlines()[0][:140]}"
                      f"  |  最内层：{str(inner).splitlines()[0][:140]}")
                rc = 1

    finally:
        try:
            if project is not None:
                project.Close()
        except Exception:
            pass
        try:
            portal.Dispose()
        except Exception:
            pass
    # SD 不支持是硬失败，优先级高于 git/zap 的 rc=1（文档承诺退出码 5）
    if sd_fail:
        return 5
    if drift and args.strict_format:
        print(f"! 有 {drift} 个块按 tia.json 要求的格式导不出来（--strict-format 判失败）")
        return 6
    if drift:
        print(f"! 有 {drift} 个块降级成别的格式（用 --strict-format 可判失败）")
    return rc


if __name__ == "__main__":
    sys.exit(main())
