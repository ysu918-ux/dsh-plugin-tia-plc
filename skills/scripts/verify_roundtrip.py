"""导回副本再编译：把文本源灌进工程的**副本**，编译 0 error 才算文本是完整的。

为什么要有这个：`update_blocks.py` 只证明"我这份源能刷新原工程"，不证明
"我把工程丢了、只剩文本，还能把它重建出来"。plccode.ai 的 Git-for-TIA 流程里
这条是验收动作之一（导回工程副本、编译、只允许 diff 出现在改动块）。

用法：
    python tools/git/verify_roundtrip.py --project work/motion_sim/tia/SimBench/SimBench.ap21 \
        --scl work/motion_sim/src

    --device PLC_1        设备名
    --keep                保留副本（排查用）
    --max-compile 5       编译最多几次

坑（都是踩过的）：
1. 副本必须**先复制再打开**，不能直接动原工程——这是本工具的整个意义。
2. 副本放在仓库内 `work/_roundtrip/`，路径锁才不会拦（锁是 update_blocks 的 path_lock）。
3. 删除顺序 DATA_BLOCK → ORGANIZATION_BLOCK → FUNCTION_BLOCK；生成顺序反过来，且要多轮重试。
"""
from __future__ import annotations

import argparse
import json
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

ROOT = Path(bridge_root())                 # <bridge>：含 tools/ 与 work/ 的那层
for _p in (Path(__file__).resolve().parent, ROOT / "tools" / "scl"):
    if _p.is_dir():
        sys.path.insert(0, str(_p))

import update_blocks as U  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import manifest as M  # noqa: E402
import changeset as C  # noqa: E402


def copy_project(project: Path, dest_root: Path, keep: bool) -> Path:
    dest_root.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dst = dest_root / f"{project.parent.name}_{stamp}"
    shutil.copytree(project.parent, dst)
    return dst / project.name


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    ap.add_argument("--device", default="PLC_1")
    ap.add_argument("--scl", required=True)
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--unit", default=None,
                    help="软件单元名（T039），auto = 跟随同名源所在单元")
    ap.add_argument("--max-compile", type=int, default=5)
    args = ap.parse_args()

    project = Path(args.project).resolve()
    if not project.exists():
        print(f"工程不存在：{project}")
        return 1
    locked = U.path_lock(project, allow_outside=False)
    if locked:
        print(locked)
        return 1

    src = Path(args.scl).resolve()
    files = sorted(src.glob("*.scl")) if src.is_dir() else [src]
    if not files:
        print(f"没有 .scl：{src}")
        return 1

    # 核对清单：重建前后源文件必须一字未动
    mf_dir = ROOT / "work" / "_roundtrip"
    mf_dir.mkdir(parents=True, exist_ok=True)
    before = M.scan([src], ("*.scl",))

    copy_path = copy_project(project, ROOT / "work" / "_roundtrip", args.keep)
    print(f"副本：{copy_path}")
    print(f"要灌回去的源：{len(files)} 个文件")

    mods = U.load_openness()
    from System.IO import FileInfo

    tia = None
    proj = None          # 打开工程失败时 finally 里不能引用未定义名（原来会 UnboundLocalError，盖掉真错）
    rc = 0
    try:
        tia = mods["TiaPortal"](mods["TiaPortalMode"].WithoutUserInterface)
        proj = tia.Projects.Open(FileInfo(str(copy_path)))
        plc = U.find_plc(proj, args.device)
        print(f"PLC：{plc.Name}")

        # 1) 删块 + 删源，再逐文件重导（批量删光后批量 Create 会失败，见 update_blocks 注释）
        plans = []
        for f in files:
            bs = U.blocks_in_file(f)
            if not bs:
                print(f"  ! {f.name} 里没解析到块，跳过")
                continue
            plans.append((f, bs))

        for f, bs in plans:
            for kind in U.ORDER_DELETE:
                for k, name in bs:
                    if k != kind:
                        continue
                    U.delete_block(plc, name, False)
        for f, _bs in plans:
            U.delete_source(plc, f.stem, False, wait=0.2)
            U.delete_source(plc, f.name, False, wait=0.2)

        imported = 0
        for f, _bs in plans:
            last = None
            for _ in range(3):
                try:
                    _grp = U.source_group_for(plc, args.unit, f.name)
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

        # 2) 生成（多轮重试：FB 之间有多背景依赖）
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
            pending = [(f, bs) for f, bs, _e in still]
            if not pending or not progress:
                break
        for f, _bs, e in pending:
            print(f"  ! 生成 {f.name} 失败：{str(e).splitlines()[0][:140]}")
            rc = 1

        # 3) 编译
        state, nerr = "?", 0
        for attempt in range(1, args.max_compile + 1):
            state, nerr = U.compile_plc(plc, mods["ICompilable"])
            if not nerr and "Error" not in state:
                break
            if attempt < args.max_compile:
                print(f"  第 {attempt}/{args.max_compile} 次没过，重试")
                time.sleep(1.5)
        if nerr or "Error" in state:
            rc = 1

        # ① 源文件核对：重建流程不该改动任何 .scl
        after = M.scan([src], ("*.scl",))
        md = M.diff_snapshots(before, after)
        if md["added"] or md["removed"] or md["changed"]:
            print("  ! 源文件在重建过程中被改动：")
            for line in M.describe({**md, "_new": after.get("files", {})}, before):
                print("    " + line)
            rc = 1
        else:
            print(f"  源文件核对：{after['count']} 个文件哈希未变")

        # ② 块字节核对：同名块两次重建的导出内容必须一致
        cur = {}
        for _f, bs in plans:
            for _k, name in bs:
                blk = U.find_block(plc, name)
                if blk is None:
                    continue
                try:
                    h = U.block_hash(blk)
                except Exception:  # noqa: BLE001
                    h = None
                if h:
                    cur[name] = h
        last_path = mf_dir / "last_run.json"
        prev_doc = {}
        if last_path.exists():
            try:
                prev_doc = json.loads(last_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                prev_doc = {}
        prev = prev_doc.get("blocks", {})
        drift = sorted(n for n in cur if n in prev and prev[n] != cur[n])
        if drift:
            print(f"  ! 与上次运行相比有 {len(drift)} 个块字节漂移：" + ", ".join(drift[:5]))
            rc = 1
        elif prev:
            print(f"  块字节核对：{len(cur)} 个块与上次运行一致")
        else:
            print(f"  块字节核对：首次记录 {len(cur)} 个块哈希")

        # ②b 官方变更指纹：整机 checksum + 每块 Code/Interface/Comments 分面
        fp = None
        try:
            fp = C.fingerprints(plc, proj)
        except Exception as e:  # noqa: BLE001
            print(f"  ! 变更指纹取不到（{type(e).__name__}: {str(e).splitlines()[0][:100]}）")
        fp_blocks = {}
        if fp:
            fp_blocks = fp["blocks"]
            prev_fp = prev_doc.get("fingerprints", {})
            fp_drift = []
            for name, faces in fp_blocks.items():
                old_faces = prev_fp.get(name)
                if not old_faces:
                    continue
                ids = sorted(k for k in set(faces) | set(old_faces)
                             if faces.get(k) != old_faces.get(k))
                if ids:
                    fp_drift.append((name, ids))
            cs = fp["checksum"].get("software", "?")
            if fp_drift:
                print(f"  ! 与上次运行相比有 {len(fp_drift)} 个块的指纹漂移：")
                for name, ids in fp_drift[:5]:
                    print(f"      {name}: {', '.join(ids)}")
                rc = 1
            elif prev_fp:
                print(f"  变更指纹核对：{len(fp_blocks)} 个块与上次一致（校验和 {cs}）")
            else:
                print(f"  变更指纹核对：首次记录 {len(fp_blocks)} 个块（校验和 {cs}）")
        try:
            last_path.write_text(json.dumps({
                "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
                "project": str(project),
                "device": args.device,
                "state": str(state),
                "errors": nerr,
                "blocks": cur,
                "checksum": (fp or {}).get("checksum", {}),
                "fingerprints": fp_blocks,
            }, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        except OSError as e:
            print(f"  ! 清单没写进去：{e}")

        print()
        if rc == 0:
            print("结论：文本源可以完整重建这个工程并编译通过（0 error）")
        else:
            print("结论：**重建不完整**，看上面哪一步失败")
    finally:
        # 先关工程再 Dispose：只 Dispose 的话 TIA 的后台索引还会攥着 PEData.idx 之类
        try:
            if proj is not None:
                proj.Close()
        except Exception:  # noqa: BLE001
            pass
        try:
            if tia is not None:
                tia.Dispose()
        except Exception:  # noqa: BLE001
            pass
        if not args.keep:
            # 实测：Dispose 之后 20 秒内文件句柄才放干净，5 次 × 1s 不够
            # （会留下 8.4 MB 的半个副本）。这里放宽到 12 次 × 1.5s，并让 CLR 收一次。
            last_err = None
            gone = False
            for i in range(12):
                try:
                    shutil.rmtree(copy_path.parent)
                    gone = True
                    break
                except Exception as e:  # noqa: BLE001
                    last_err = e
                    time.sleep(1.5)
                    try:
                        import System
                        System.GC.Collect()
                        System.GC.WaitForPendingFinalizers()
                    except Exception:  # noqa: BLE001
                        pass
            if gone:
                print("副本已删除（--keep 可保留）")
            else:
                print(f"  ! 副本没删干净（{type(last_err).__name__}），下次跑前先删：{copy_path.parent}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
