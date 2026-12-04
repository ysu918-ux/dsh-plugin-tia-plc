# -*- coding: utf-8 -*-
"""把"改 SCL → 进 TIA"的四步法固化成一条命令。

背景（踩过的坑）：`GenerateBlocksFromExternalSource` **是从项目里保存的那份外部源
文本重新生成**，所以只删块、或只重导源，块都不会真的更新，而编译照样 0 error。
正确的四步是：

    删块  →  删源  →  重导源  →  生成

本脚本按这四步做，并且**默认导出一次 .s7dcl 做两道校验**：
- `--expect "代码片段"`：导出里必须出现这行（或 `--show-export` 直接打印内容）
- **哈希闸**：改前/改后各算一次块内容的 sha256，块内容没变就报 `未变` 并以退出码 2 结束
  （`--allow-unchanged` 可放行）。这条挡的正是"工具说 success、块却没动"那类坑。

用法：
  python update_blocks.py --project <ap21> --device PLC_1 --scl <文件或目录>
                          [--expect "bReset := #bReset"] [--show-export]
                          [--allow-unchanged] [--no-compile] [--no-save] [--dry-run]
                          [--no-snapshot] [--undo-dir <目录>] [--unit <单元名|auto>]

撤销（写前自动快照，--undo 回滚最近一次）：
  每次真正写入前，会把**将被删/改的原有块**导出到 <undo>/<时间戳>/blocks/ 并写 manifest.json。
  出问题时执行下面命令即可把最近一次改动回滚（把工程恢复到写前状态）：
    python update_blocks.py --project <ap21> --device PLC_1 --undo
  指定某次快照：--undo --undo-dir <undo>/<时间戳>；快照默认放在本包 work/_undo/。
  （快照只备份"被改的块"，不备份整个工程；回滚后仍会编译并保存。）

例：
  python update_blocks.py --project <工程目录>/SimBench.ap21 --device PLC_1 \
         --scl <工作区>\\work\\motion_sim\\src

注意：脚本用无界面方式打开工程，**TIA 界面里不能已经打开同一个工程**
（会报 "已在计算机上被用户 Administrator 打开"）。整个过程约 1–2 分钟。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import tempfile
from pathlib import Path


import uuid
import contextlib as _contextlib
import shutil as _shutil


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

# Openness 目录不写死：TIA_PORTAL_DIR > 常见安装位置 > V21 默认候选（见 tia_paths.py）
_HERE = Path(__file__).resolve().parent
for _p in (_HERE, _HERE.parent, _HERE.parent.parent):
    if (_p / "tia_paths.py").is_file():
        sys.path.insert(0, str(_p))
        break
else:
    sys.path.insert(0, str(_HERE))
from tia_paths import portal_api_bin, bridge_root  # noqa: E402

API, BIN = portal_api_bin()

RE_BLOCK = re.compile(
    r'\b(FUNCTION_BLOCK|FUNCTION|ORGANIZATION_BLOCK|DATA_BLOCK)\b\s*"?([A-Za-z_][\w]*)"?',
    re.I)

ORDER_DELETE = ("DATA_BLOCK", "ORGANIZATION_BLOCK", "FUNCTION_BLOCK", "FUNCTION")
ORDER_GEN = ("FUNCTION_BLOCK", "FUNCTION", "DATA_BLOCK", "ORGANIZATION_BLOCK")


def _bc(watchdog: float = 0.0):
    """面包屑（可选）：出怪事时用 `python bc.py --site` 看崩在哪。

    `watchdog` > 0 时给每次 Openness 调用上表：超过 N 秒没返回就写一条 WATCHDOG
    并硬退出（退出码 9）。无人值守时必须有——TIA 弹模态框时调用会永远阻塞。
    """
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from bc import Breadcrumb
        return Breadcrumb(watchdog=watchdog)
    except Exception:
        class _Null:
            def before(self, *a, **k): pass
            def returned(self, *a, **k): pass
            def step(self, *a, **k): return _null_ctx()
        return _Null()


class _null_ctx:
    def __enter__(self): return self
    def __exit__(self, *a): return False


def load_openness():
    sys.path.append(API)
    sys.path.append(BIN)
    import clr  # noqa: F401
    clr.AddReference(os.path.join(BIN, "Siemens.Engineering.Contract.dll"))
    clr.AddReference(os.path.join(API, "Siemens.Engineering.Base.dll"))
    clr.AddReference(os.path.join(API, "Siemens.Engineering.Step7.dll"))
    from Siemens.Engineering import TiaPortal, TiaPortalMode
    from Siemens.Engineering.HW.Features import SoftwareContainer
    from Siemens.Engineering.SW import PlcSoftware
    from Siemens.Engineering.Compiler import ICompilable
    from Siemens.Engineering.SW import FingerprintProvider
    try:  # SD 文档导入选项（回滚 .s7dcl 用）；个别版本命名不同，取不到就置 None
        from Siemens.Engineering import ImportDocumentOptions
    except Exception:  # noqa: BLE001
        ImportDocumentOptions = None
    return dict(TiaPortal=TiaPortal, TiaPortalMode=TiaPortalMode,
                SoftwareContainer=SoftwareContainer, PlcSoftware=PlcSoftware,
                ICompilable=ICompilable, FingerprintProvider=FingerprintProvider,
                ImportDocumentOptions=ImportDocumentOptions)


def fp_of(block, mods):
    """块的指纹表（Code/Interface/Comments/ProgramCode…）。

    比"导出整块再算 sha256"便宜一个数量级（一次 IPC 调用，~0.01 s），
    用来判断"这个块上次生成之后到底动没动"。
    """
    try:
        prov = block.GetService[mods["FingerprintProvider"]]()
    except Exception:
        return {}
    if prov is None:
        return {}
    out = {}
    try:
        for f in prov.GetFingerprints():
            try:
                out[str(getattr(f, "Id", ""))] = str(getattr(f, "Value", ""))
            except Exception:
                pass
    except Exception:
        return {}
    return out


def sha_of(path: Path) -> str:
    import hashlib
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()[:16]


def blocks_in_file(path: Path):
    """返回 [(kind, name)]，按文件里的出现顺序。"""
    src = path.read_text(encoding="utf-8-sig", errors="replace")
    return [(m.group(1).upper(), m.group(2)) for m in RE_BLOCK.finditer(src)]


def find_plc(project, device_name):
    from Siemens.Engineering.SW import PlcSoftware
    from Siemens.Engineering.HW.Features import SoftwareContainer
    for dev in project.Devices:
        for item in walk_items(dev.DeviceItems):
            if item.Name != device_name:
                continue
            svc = item.GetService[SoftwareContainer]()
            if svc is None:
                continue
            # SoftwareContainer.Software 直接就是这个设备的软件对象（PLC 时即 PlcSoftware）
            if isinstance(svc.Software, PlcSoftware):
                return svc.Software
    raise SystemExit(f"工程里找不到设备 {device_name} 的 PLC 软件")


def walk_items(items):
    for it in items:
        yield it
        for sub in walk_items(it.DeviceItems):
            yield sub


def all_block_groups(system_group):
    yield system_group
    for g in system_group.Groups:
        yield from all_block_groups(g)


def plc_units(plc):
    """S7-1500 软件单元（S7-1200 等没有单元时返回空表）。

    入口是 ``plc.GetService[PlcUnitProvider]().UnitGroup.Units``；设备不支持软件单元、
    或旧版 API 没有这个服务时一律当"没有单元"处理，不影响老工程。
    """
    try:
        from Siemens.Engineering.HW.Features import PlcUnitProvider
    except Exception:
        return []
    try:
        provider = plc.GetService[PlcUnitProvider]()
    except Exception:
        return []
    if provider is None:
        return []
    try:
        return [u for u in provider.UnitGroup.Units]
    except Exception:
        return []


def unit_label(unit) -> str:
    try:
        return str(unit.Name)
    except Exception:
        return "?"


def block_group_roots(plc):
    """[(标签, 块根组)]：PLC 根 + 每个软件单元（T039）。"""
    roots = [("PLC 根", plc.BlockGroup)]
    for u in plc_units(plc):
        try:
            roots.append((f"单元 {unit_label(u)}", u.BlockGroup))
        except Exception:
            continue
    return roots


def source_scopes(plc):
    """[(标签, 外部源组)]：PLC 根 + 每个软件单元（T039）。"""
    scopes = [("PLC 根", plc.ExternalSourceGroup)]
    for u in plc_units(plc):
        try:
            scopes.append((f"单元 {unit_label(u)}", u.ExternalSourceGroup))
        except Exception:
            continue
    return scopes


def iter_blocks(plc):
    """[(标签, 块)]：根和所有单元里的块（含嵌套组）。"""
    for label, root in block_group_roots(plc):
        for grp in all_block_groups(root):
            for b in grp.Blocks:
                yield label, b


def group_holding_source(plc, name):
    """同名外部源在哪个组里：返回 (标签, 组)，没有就 (None, None)。"""
    for label, grp in source_scopes(plc):
        try:
            for s in grp.ExternalSources:
                if s.Name == name:
                    return label, grp
        except Exception:
            continue
    return None, None


def source_group_for(plc, unit, src_name):
    """导入外部源该往哪个组放（T039）。

    ``--unit auto``：同名源已在某个单元 → 就地更新，否则放 PLC 根；
    ``--unit <名>``：固定放该单元；不给：放 PLC 根（老行为）。
    """
    if not unit:
        return plc.ExternalSourceGroup
    if unit != "auto":
        for label, grp in source_scopes(plc):
            if label == f"单元 {unit}" or label == unit:
                return grp
        names = ", ".join(lbl.split(" ", 1)[-1] for lbl, _ in source_scopes(plc)[1:]) or "（无）"
        raise SystemExit(f"没有软件单元 {unit!r}；现有单元：{names}")
    _label, grp = group_holding_source(plc, src_name)
    return grp if grp is not None else plc.ExternalSourceGroup


def find_block(plc, name):
    """按名字找块：PLC 根和所有软件单元都找（T039）。"""
    for _label, b in iter_blocks(plc):
        if b.Name == name:
            return b
    return None


def delete_block(plc, name, dry):
    b = find_block(plc, name)
    if b is None:
        print(f"    - 块 {name} 不存在，跳过删除")
        return False
    if dry:
        print(f"    - [dry] 会删除块 {name}")
        return True
    b.Delete()
    print(f"    - 已删除块 {name}")
    return True


def block_group_of(plc, block):
    """块所在的组：回滚时导回原位（软件单元里的块不能塞回 PLC 根）。"""
    if block is None:
        return None
    for _label, root in block_group_roots(plc):
        for grp in all_block_groups(root):
            try:
                for b in grp.Blocks:
                    if b.Name == block.Name:
                        return grp.Blocks
            except Exception:
                continue
    return None


def find_source(plc, name):
    """按名字找外部源：PLC 根和所有软件单元都找（T039）。"""
    for _label, grp in source_scopes(plc):
        try:
            for s in grp.ExternalSources:
                if s.Name == name:
                    return s
        except Exception:
            continue
    return None


def delete_source(plc, name, dry, wait: float = 0.0):
    """删外部源，并且**删完确认真的没了**——删不掉就重导同名源会报
    "The name is not unique."（这个坑真实踩过）。"""
    s = find_source(plc, name)
    if s is None:
        return False
    if dry:
        print(f"    - [dry] 会删除外部源 {name}")
        return True
    for attempt in range(3):
        try:
            s = find_source(plc, name)
            if s is None:
                break
            s.Delete()
        except Exception as e:
            print(f"    ! 删外部源 {name} 第 {attempt + 1} 次失败：{str(e).splitlines()[0][:120]}")
        if wait:
            time.sleep(wait)
        if find_source(plc, name) is None:
            break
    if find_source(plc, name) is not None:
        print(f"    ! 外部源 {name} 删不掉（后面重导会撞重名）")
        return False
    print(f"    - 已删除外部源 {name}")
    return True


def compile_plc(plc, ICompilable):
    res = plc.GetService[ICompilable]().Compile()
    state = str(res.State)
    msgs = []
    for m in res.Messages:
        st, txt = "?", str(m)
        for attr in ("State", "Message", "Description", "Text"):
            try:
                v = getattr(m, attr)
            except Exception:
                continue
            if v is None:
                continue
            if attr == "State":
                st = str(v)
            else:
                txt = str(v)
        msgs.append((st, txt))
    errs = [m for m in msgs if m[0].lower().startswith("error")]
    warns = [m for m in msgs if m[0].lower().startswith("warning")]
    print(f"  编译：{state}  error={len(errs)} warning={len(warns)}")
    for st, txt in (errs + warns)[:8]:
        print(f"    [{st}] {txt[:160]}")
    return state, len(errs)


def load_store(path):
    """读"上次记录"的块哈希表。文件不在/坏了都当空表（首次运行）。"""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_store(path, data):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(
        json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")


# ---------------- 写前快照 / 撤销（--undo） ----------------

def undo_root(explicit=None) -> Path:
    """撤销快照根目录：--undo-dir > 环境变量 TIA_UNDO_DIR > 本包 work/_undo。"""
    if explicit:
        return Path(explicit).resolve()
    env = os.environ.get("TIA_UNDO_DIR")
    if env:
        return Path(env).expanduser().resolve()
    return Path(bridge_root()) / "work" / "_undo"


def latest_snapshot(root: Path):
    """取最近一次快照目录（含 manifest.json 的子目录里名字最大的那个）。"""
    if not root or not root.is_dir():
        return None
    cands = [d for d in root.iterdir() if d.is_dir() and (d / "manifest.json").exists()]
    return max(cands, key=lambda d: d.name) if cands else None


def snapshot_blocks(plc, names, root: Path, project_path: Path, device: str,
                    scl_files, dry: bool):
    """把即将被删/改的**原有**块导出到快照目录，返回快照目录（无块可存则 None）。

    只备份"会被动到的块"，不备份整个工程。know-how 保护块导不出，会记入失败清单
    并提示用户自行用 .zap 归档——这类块回滚不了。
    """
    from System.IO import DirectoryInfo
    existing = [n for n in dict.fromkeys(names) if find_block(plc, n) is not None]
    if not existing:
        print("  快照：没有已存在的块需要备份（本次全是新增）")
        return None
    if dry:
        print(f"  [dry] 会快照 {len(existing)} 个块：{', '.join(existing)}")
        return None
    ts = time.strftime("%Y%m%d-%H%M%S")
    dest = root / ts
    blocks_dir = dest / "blocks"
    blocks_dir.mkdir(parents=True, exist_ok=True)
    saved, failed = [], []
    for name in existing:
        b = find_block(plc, name)
        sub = blocks_dir / name
        sub.mkdir(parents=True, exist_ok=True)
        try:
            b.ExportAsDocuments(DirectoryInfo(str(sub)), b.Name)
            if list(sub.glob("*.s7dcl")):
                saved.append(name)
            else:
                failed.append(name)
        except Exception as e:  # noqa: BLE001
            failed.append(name)
            print(f"  ! 快照 {name} 失败：{str(e).splitlines()[0][:140]}")
    manifest = {
        "timestamp": ts,
        "project": str(project_path),
        "device": device,
        "blocks": saved,
        "sources": [str(x) for x in scl_files],
    }
    (dest / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"  已快照 {len(saved)} 个块 → {dest}")
    if failed:
        print(f"  ! {len(failed)} 个块无法快照（多为 know-how 保护）：{', '.join(failed)}"
              " —— 这些块回滚不了，动前请自行用 .zap 归档")
    return dest


def undo_last(mods, project_path: Path, device: str, snap: Path,
              no_compile: bool, no_save: bool) -> int:
    """把工程恢复到某次快照之前：删当前块 → 导入快照 .s7dcl → 编译 → 保存。"""
    from System.IO import FileInfo
    man = json.loads((snap / "manifest.json").read_text(encoding="utf-8"))
    names = man.get("blocks") or []
    if not names:
        print("快照里没有可回滚的块")
        return 1
    src_proj = man.get("project")
    if src_proj and Path(src_proj).resolve() != project_path.resolve():
        print(f"! 注意：快照来自另一个工程 {src_proj}")
        print("  确认要对当前 --project 回滚就继续；否则用 --undo-dir 指定正确快照")
    opts = mods.get("ImportDocumentOptions")
    tia = mods["TiaPortal"](mods["TiaPortalMode"].WithoutUserInterface)
    project = None
    rc = 0
    try:
        project = tia.Projects.Open(FileInfo(str(project_path)))
        plc = find_plc(project, device)
        print(f"已打开工程：{project.Name} / {plc.Name}，回滚 {len(names)} 个块")
        for name in names:
            sub = snap / "blocks" / name
            if not list(sub.glob("*.s7dcl")):
                print(f"  ! {name}: 快照里没有 .s7dcl，跳过")
                rc = 1
                continue
            b = find_block(plc, name)
            comp = block_group_of(plc, b) if b is not None else None
            if b is not None:
                b.Delete()
            try:
                comp = comp if comp is not None else plc.BlockGroup.Blocks
                if opts is not None:
                    comp.ImportFromDocuments(str(sub), name, opts.Override)
                else:
                    comp.ImportFromDocuments(str(sub), name)
                print(f"  已恢复 {name}")
            except Exception as e:  # noqa: BLE001
                print(f"  ! 恢复 {name} 失败：{str(e).splitlines()[0][:160]}")
                print(f"     快照文件在：{sub}（可手动 ImportFromDocuments 导入）")
                rc = 1
        if not no_compile:
            print("\n== 回滚后编译 ==")
            state, nerr = compile_plc(plc, mods["ICompilable"])
            if nerr or "Error" in state:
                rc = 1
        if not no_save:
            project.Save()
            print("\n已保存工程（回滚完成）")
    finally:
        try:
            if project is not None:
                project.Close()
        except Exception:
            pass
        try:
            tia.Dispose()
        except Exception:
            pass
    return rc


def block_hash(block):
    """导出块，算内容稳定哈希（去 BOM、去行尾空白）。失败返回 None。"""
    from System.IO import DirectoryInfo
    with _tempdir() as td:
        block.ExportAsDocuments(DirectoryInfo(td), block.Name)
        files = sorted(Path(td).glob("*.s7dcl"))
        if not files:
            return None
        text = files[0].read_text(encoding="utf-8-sig", errors="replace")
    norm = "\n".join(ln.rstrip() for ln in text.splitlines()).strip()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def export_and_check(block, expect, show):
    from System.IO import DirectoryInfo
    with _tempdir() as td:
        d = Path(td)
        block.ExportAsDocuments(DirectoryInfo(td), block.Name)
        files = sorted(d.glob("*.s7dcl"))
        if not files:
            print("    ! 导出没有 .s7dcl，无法校验")
            return None
        text = files[0].read_text(encoding="utf-8-sig", errors="replace")
    if show:
        print("    ---- 导出内容（前 40 行）----")
        for line in text.splitlines()[:40]:
            print("    | " + line)
    if expect:
        ok = expect.replace(" ", "") in text.replace(" ", "")
        print(f"    校验 `{expect}`：{'通过' if ok else '**没找到**'}")
        return ok
    return None


REPO_ROOT = Path(bridge_root())


def path_lock(project: Path, allow_outside: bool) -> str | None:
    """工程路径必须在本仓库内。

    动机：代理最容易犯的错不是"写错代码"，是"打开并改错了工程"。
    把工程路径锁在工作目录内，越界就直接不干（plccode.ai 的窄包装器实践）。
    """
    p = Path(project).resolve()
    if allow_outside:
        print(f"  ! 已 --allow-outside：允许操作仓库外工程 {p}")
        return None
    try:
        p.relative_to(REPO_ROOT)
    except ValueError:
        return (f"拒绝：工程不在本仓库内\n"
                f"    工程：{p}\n"
                f"    仓库：{REPO_ROOT}\n"
                f"    → 确实要动外部工程就加 --allow-outside（并确认那是你要改的那个）")
    return None



def preflight(project, plc, allow_protected: bool) -> int:
    """写前闸：know-how 保护块 / UMAC 受保护工程 / F 块。

    为什么要在动任何块之前做：这三类对象一旦被"删块 + 重导"覆盖，
    轻则丢保护、重则改坏安全逻辑，而 Openness 不会给任何警告。
    返回 0 = 可继续；4 = 拒绝（--allow-protected 可放行前两类）。
    """
    problems = []

    protected = []
    for grp in (_g for _l, _r in block_group_roots(plc) for _g in all_block_groups(_r)):
        for b in grp.Blocks:
            try:
                if b.IsKnowHowProtected:
                    protected.append(b.Name)
            except Exception:
                pass
    if protected:
        problems.append(f"know-how 保护块 {len(protected)} 个（可导出、不可导入）：{', '.join(protected[:5])}")

    try:
        from Siemens.Engineering.Umac import UmacConfigurator
        u = project.GetService[UmacConfigurator]()
        if u is not None:
            rights = list(u.EngineeringFunctionRights)
            if rights:
                problems.append(f"工程受 UMAC 保护，功能权限 {len(rights)} 项；"
                                f"缺 'Modify Project via Openness API' 时会写失败")
    except Exception:
        pass

    try:
        from Siemens.Engineering.Safety import SafetySignatureProvider
        fblocks = []
        for grp in (_g for _l, _r in block_group_roots(plc) for _g in all_block_groups(_r)):
            for b in grp.Blocks:
                try:
                    if b.GetService[SafetySignatureProvider]() is not None:
                        fblocks.append(b.Name)
                except Exception:
                    pass
        if fblocks:
            problems.append(f"F 块 {len(fblocks)} 个：{', '.join(fblocks[:5])}（改它们要走安全签名流程）")
    except Exception:
        pass

    if problems:
        print("写前闸：")
        for x in problems:
            print("  - " + x)
        if allow_protected:
            print("  -> --allow-protected：继续（风险自担）")
            return 0
        print("  -> 已拒绝。确认要动这些对象时加 --allow-protected；"
              "know-how 块本身也回灌不了，删了只能从 .zap 归档恢复。")
        return 4
    return 0


def _self_test_units() -> bool:
    """T039：不连 TIA，用假对象验证"根 + 软件单元"的查找/放置逻辑。"""
    import types

    saved = {}
    for name in ("Siemens", "Siemens.Engineering", "Siemens.Engineering.HW",
                 "Siemens.Engineering.HW.Features"):
        saved[name] = sys.modules.get(name)
    mod = types.ModuleType("Siemens.Engineering.HW.Features")

    class PlcUnitProvider:  # noqa: N801 - 与 Openness 同名
        pass

    mod.PlcUnitProvider = PlcUnitProvider
    for name in ("Siemens", "Siemens.Engineering", "Siemens.Engineering.HW"):
        sys.modules[name] = types.ModuleType(name)
    sys.modules["Siemens.Engineering.HW.Features"] = mod
    try:
        class _Src:
            def __init__(self, n):
                self.Name = n

        class _SrcGroup:
            def __init__(self, names):
                self.ExternalSources = [_Src(n) for n in names]

        class _Blk:
            def __init__(self, n):
                self.Name = n

        class _Grp:
            def __init__(self, blocks):
                self.Blocks = [_Blk(n) for n in blocks]
                self.Groups = []

        class _Unit:
            def __init__(self, name, blocks, sources):
                self.Name = name
                self.BlockGroup = _Grp(blocks)
                self.ExternalSourceGroup = _SrcGroup(sources)

        class _Svc:
            def __init__(self, mapping):
                self.mapping = mapping

            def __getitem__(self, key):
                return self.mapping[key]

        class _Plc:
            def __init__(self, blocks=(), sources=(), units=()):
                self.BlockGroup = _Grp(blocks)
                self.ExternalSourceGroup = _SrcGroup(sources)
                self.GetService = _Svc(
                    {PlcUnitProvider: lambda: type("P", (), {
                        "UnitGroup": type("U", (), {"Units": list(units)})()})()})

        unit = _Unit("UnitA", ["FB_InUnit"], ["UnitA.scl"])
        plc = _Plc(["FB_InRoot"], ["root.scl"], [unit])

        checks = [
            len(source_scopes(plc)) == 2,
            len(block_group_roots(plc)) == 2,
            find_source(plc, "UnitA.scl") is not None,
            find_source(plc, "root.scl") is not None,
            find_block(plc, "FB_InUnit") is not None,
            find_block(plc, "FB_InRoot") is not None,
            source_group_for(plc, "auto", "UnitA.scl") is unit.ExternalSourceGroup,
            source_group_for(plc, "auto", "new.scl") is plc.ExternalSourceGroup,
            source_group_for(plc, None, "x.scl") is plc.ExternalSourceGroup,
            source_group_for(plc, "UnitA", "y.scl") is unit.ExternalSourceGroup,
            block_group_of(plc, find_block(plc, "FB_InUnit")) is unit.BlockGroup.Blocks,
        ]
        try:
            source_group_for(plc, "NoSuchUnit", "z.scl")
            checks.append(False)
        except SystemExit:
            checks.append(True)
        return all(checks)
    finally:
        for name, old in saved.items():
            if old is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old


def self_test() -> int:
    """`--self-test`：不连 TIA，只验证写前闸的判定逻辑（selftest.py 用它）。"""
    class _B:
        def __init__(self, n, p):
            self.Name, self.IsKnowHowProtected = n, p

        def GetService(self, *a):
            raise RuntimeError("stub")

    class _G:
        def __init__(self, blocks):
            self.Blocks, self.Groups = blocks, []

    class _P:
        def __init__(self, blocks):
            self.BlockGroup = _G(blocks)

        def GetService(self, *a):
            raise RuntimeError("stub")

    clean = preflight(_P([]), _P([_B("FB_A", False)]), False)
    dirty = preflight(_P([]), _P([_B("FB_A", True)]), False)
    forced = preflight(_P([]), _P([_B("FB_A", True)]), True)
    ok = (clean, dirty, forced) == (0, 4, 0)
    print("preflight 干净=%d 保护块=%d 放行=%d -> %s"
          % (clean, dirty, forced, "ok" if ok else "FAILED"))

    # 快照/撤销的纯逻辑（不连 TIA）：latest_snapshot 取最新、manifest 能读回
    undo_ok = False
    try:
        with _tempdir() as td:
            r = Path(td)
            for ts in ("20260101-000000", "20260102-000000"):
                d = r / ts
                (d / "blocks").mkdir(parents=True)
                (d / "manifest.json").write_text(
                    json.dumps({"timestamp": ts, "blocks": ["FB_A"]}, ensure_ascii=False),
                    encoding="utf-8")
            snap = latest_snapshot(r)
            undo_ok = (snap is not None and snap.name == "20260102-000000"
                       and json.loads((snap / "manifest.json").read_text(encoding="utf-8"))
                       .get("blocks") == ["FB_A"]
                       and latest_snapshot(r / "nope") is None)
    except Exception:  # noqa: BLE001
        undo_ok = False
    print("undo 快照查找 -> %s" % ("ok" if undo_ok else "FAILED"))

    units_ok = _self_test_units()
    print("软件单元 T039（根 + 单元查找/放置）-> %s" % ("ok" if units_ok else "FAILED"))
    return 0 if (ok and undo_ok and units_ok) else 1


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "--self-test":
        return self_test()
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    ap.add_argument("--device", default="PLC_1")
    ap.add_argument("--unit", default=None,
                    help="软件单元名（T039）：外部源导入/查找限定在该单元；"
                         "auto = 同名源已在哪个单元就更新哪个，否则放回 PLC 根")
    ap.add_argument("--scl", required=False, default=None,
                    help="一个 .scl 文件或目录（--undo 时不需要）")
    ap.add_argument("--expect", default="", help="导出里必须出现的代码片段")
    ap.add_argument("--show-export", action="store_true")
    ap.add_argument("--allow-unchanged", action="store_true",
                    help="块内容没变也放行（默认视为异常，退出码 2）")
    ap.add_argument("--no-compile", action="store_true")
    ap.add_argument("--no-save", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--hash-store", default=None,
                    help="读侧哈希表路径，默认 <工程目录>/../../block_hashes.json")
    ap.add_argument("--no-hash-check", action="store_true",
                    help="不与上次记录比对（首次接入时用）")
    ap.add_argument("--force", action="store_true",
                    help="项目被外部改过也继续（确认那是你自己的改动）")
    ap.add_argument("--max-compile", type=int, default=5,
                    help="最多编译几次（默认 5，0 之外必须 >0）。借 plccode.ai 的"
                         "窄包装器实践：编译循环不设上限时，代理会无限重试把时间烧光")
    ap.add_argument("--timeout", type=float, default=300.0,
                    help="单次 Openness 调用最多等多少秒（默认 300）；超时写 WATCHDOG 并硬退出，"
                         "退出码 9。TIA 弹模态框时 API 会永远阻塞，无人值守必须设")
    ap.add_argument("--no-timeout", action="store_true",
                    help="关掉看门狗（只在交互式调试时用）")
    ap.add_argument("--allow-protected", action="store_true",
                    help="know-how 保护块 / UMAC 受保护工程也继续（默认拒绝，退出码 4）")
    ap.add_argument("--allow-outside", action="store_true",
                    help="允许操作本仓库之外的工程（默认拒绝：只准动 "
                         "<TIA_SKILL>\bridge 里的工程）")
    ap.add_argument("--undo", action="store_true",
                    help="回滚最近一次写入：用写前快照把被改的块恢复原状（不需要 --scl）")
    ap.add_argument("--undo-dir", default=None,
                    help="快照目录：写入时作为快照根；--undo 时可为具体某次快照或快照根")
    ap.add_argument("--no-snapshot", action="store_true",
                    help="写入前不做快照（默认做，供 --undo 回滚）")
    args = ap.parse_args()

    # —— 撤销分支：不需要 --scl，先把工程恢复到某次快照之前 ——
    if args.undo:
        locked = path_lock(Path(args.project), args.allow_outside)
        if locked:
            print(locked)
            return 1
        if args.undo_dir:
            p = Path(args.undo_dir).resolve()
            snap = p if (p / "manifest.json").exists() else latest_snapshot(p)
        else:
            snap = latest_snapshot(undo_root())
        if snap is None or not (snap / "manifest.json").exists():
            print("没有可回滚的快照（正常跑一次写入会自动生成；或用 --undo-dir 指定）")
            return 1
        print(f"回滚快照：{snap}")
        mods = load_openness()
        return undo_last(mods, Path(args.project).resolve(), args.device, snap,
                         args.no_compile, args.no_save)

    if not args.scl:
        print("缺少 --scl（或改用 --undo 回滚）")
        return 1

    files = []
    # 必须绝对路径：Openness 的 CreateFromFile 按 TIA 进程的工作目录解析相对路径，
    # 传相对路径会报 "Error when calling method 'Create'"（没有内部异常，极难查）。
    locked = path_lock(Path(args.project), args.allow_outside)
    if locked:
        print(locked)
        return 1
    if args.max_compile < 1:
        print("拒绝：--max-compile 必须 ≥ 1")
        return 1

    p = Path(args.scl).resolve()
    if p.is_dir():
        files = sorted(p.glob("*.scl"))
    elif p.exists():
        files = [p]
    if not files:
        raise SystemExit(f"没有找到 .scl：{args.scl}")

    mods = load_openness()
    from System.IO import FileInfo

    bc = _bc(0.0 if args.no_timeout else args.timeout)
    with bc.step("new TiaPortal(WithoutUserInterface)"):
        tia = mods["TiaPortal"](mods["TiaPortalMode"].WithoutUserInterface)
    project = None
    rc = 0
    try:
        with bc.step("Projects.Open", obj=None):
            project = tia.Projects.Open(FileInfo(str(Path(args.project).resolve())))
        print(f"已打开工程：{project.Name}")
        plc = find_plc(project, args.device)
        print(f"PLC 软件：{plc.Name}")

        rc = preflight(project, plc, args.allow_protected)
        if rc:
            return rc

        plan = []          # [(file, [(kind,name)])]
        for f in files:
            bs = blocks_in_file(f)
            if not bs:
                print(f"  ! {f.name} 里没解析到块，跳过")
                continue
            plan.append((f, bs))

        store_path = (Path(args.hash_store) if args.hash_store
                      else Path(args.project).resolve().parents[2] / "block_hashes.json")
        store = {} if args.dry_run else load_store(store_path)

        # 0a) 先只取指纹（一次 IPC，~0.01 s/块；导出整块才是贵的那个）
        before, fps = {}, {}
        if not args.dry_run:
            for f, bs in plan:
                for _k, name in bs:
                    b = find_block(plc, name)
                    if b is not None:
                        fps[name] = fp_of(b, mods)

            # —— 快速通道（T025）：源码 sha 与块指纹都没变 → 这个文件不用动 ——
            skip_files = set()
            if store and not args.no_hash_check and not args.force:
                for f, bs in plan:
                    ssha = sha_of(f)
                    if not bs:
                        continue
                    if all(isinstance(store.get(nm), dict)
                           and store[nm].get("src") == ssha
                           and store[nm].get("fp") == fps.get(nm)
                           and fps.get(nm)
                           for _k, nm in bs):
                        skip_files.add(f)
                if skip_files:
                    print(f"\n== 快速通道：{len(skip_files)} 个文件源码与工程都没变，整文件跳过 ==")
                    for f in sorted(skip_files, key=lambda x: x.name):
                        print(f"  = {f.name}")

        work_plan = [(f, bs) for f, bs in plan if f not in skip_files] if not args.dry_run else plan

        # 0b) 改前哈希快照（只对要动的块做，省掉整块导出）
        if work_plan and not args.dry_run:
            for f, bs in work_plan:
                for _k, name in bs:
                    b = find_block(plc, name)
                    if b is None:
                        continue
                    try:
                        h = block_hash(b)
                        if h:
                            before[name] = h
                    except Exception as e:
                        print(f"  ! 改前导出 {name} 失败：{str(e).splitlines()[0][:120]}")

            if before:
                print(f"\n改前哈希：{len(before)} 个块")

                # —— 读侧哈希闸（T030）：项目是不是被"别人"改过 ——
                # 思路借自 Czarnak/tia-portal-mcp 的 contentHash / expectedContentHash：
                # 我们上次把"读到的块"的哈希记下来；这次动手前再读一遍，对不上说明
                # 有人在 TIA 里手改过（或者另一个脚本改过）。这时必须停下来问，
                # 否则我们的"删块+重导"会把这个人的改动覆盖掉。
                if store and not args.no_hash_check:
                    print("\n== 读侧哈希闸（上次记录 vs 现在的项目）==")
                    drifted = []
                    fresh = 0
                    for name, h in sorted(before.items()):
                        rec = store.get(name)
                        old = rec.get("hash") if isinstance(rec, dict) else rec
                        if old is None:
                            fresh += 1
                            print(f"  + {name}: 首次记录 {h}")
                        elif old != h:
                            drifted.append(name)
                            print(f"  ! {name}: {old} → {h}  ← 记录之后被改过")
                        else:
                            print(f"  = {name}: {h}")
                    if fresh:
                        print(f"  （{fresh} 个块没有记录，按新增处理）")
                    if drifted and not args.force:
                        print(f"\n  拒绝继续：{len(drifted)} 个块与记录不一致 "
                              f"（{', '.join(drifted)}）")
                        print("  → 是自己刚在 TIA 里改的就加 --force；第一次接入用 --no-hash-check")
                        return 3
                    if drifted:
                        print("  已 --force：继续（新哈希会在成功后被记录）")

        # 1a) 写前快照（供 --undo 回滚）：把将被删/改的原有块导出到 <undo>/<时间戳>/
        if work_plan and not args.dry_run and not args.no_snapshot:
            names_to_snap = []
            for _f, bs in work_plan:
                for _k, nm in bs:
                    names_to_snap.append(nm)
            snapshot_blocks(plc, names_to_snap, undo_root(args.undo_dir),
                            Path(args.project).resolve(), args.device,
                            [f for f, _ in work_plan], False)

        # 1+2+3) 逐文件：删块 → 删源 → 重导源
        #      （不要再"先全删完再一次全导入"：批量删光后批量 Create 会莫名其妙失败，
        #        单个文件删完立刻重导则稳定成功——2026-11-17 实测）
        for f, bs in work_plan:
            print(f"\n[{f.name}]")
            for kind in ORDER_DELETE:
                for k, name in bs:
                    if k != kind:
                        continue
                    try:
                        delete_block(plc, name, args.dry_run)
                    except Exception as e:
                        print(f"    ! 删除块 {name} 失败：{str(e).splitlines()[0][:160]}")
            delete_source(plc, f.stem, args.dry_run, wait=0.2)
            delete_source(plc, f.name, args.dry_run, wait=0.2)

            if args.dry_run:
                print(f"  [dry] 会导入外部源 {f.name}")
                continue
            last = None
            for attempt in range(3):
                try:
                    _grp = source_group_for(plc, args.unit, f.name)
                    _grp.ExternalSources.CreateFromFile(f.name, str(f))
                    print(f"  已导入外部源 {f.name}")
                    last = None
                    break
                except Exception as e:
                    last = e
                    time.sleep(1.0)
            if last is None:
                continue
            msg = str(last).splitlines()[0][:160]
            inner = getattr(last, "InnerException", None)
            while inner is not None:
                msg += " | " + str(getattr(inner, "Message", inner)).splitlines()[0][:160]
                inner = getattr(inner, "InnerException", None)
            print(f"  ! 导入 {f.name} 失败：{msg}")
            rc = 1

        # 4) 生成
        if not args.dry_run:
            # 生成顺序按依赖：FB/FC → 实例 DB → OB。但 FB 之间还有多背景引用，
            # 所以再套一层"多轮重试"：某块依赖的块还没生成时会失败，下一轮再试。
            idx = {k: i for i, k in enumerate(ORDER_GEN)}
            pending = sorted(work_plan, key=lambda fb: min(idx.get(k, 9) for k, _ in fb[1]))
            for _pass in range(len(pending) + 1):
                still, progress = [], False
                for f, bs in pending:
                    src = find_source(plc, f.name)
                    if src is None:
                        continue
                    try:
                        src.GenerateBlocksFromSource()
                        print(f"  已生成：{f.name}")
                        progress = True
                    except Exception as e:
                        still.append((f, bs, e))
                pending = [(f, bs) for f, bs, _e in still]
                if not pending:
                    break
                if not progress:
                    break
            for f, bs, e in still:
                msg = str(e)
                try:
                    if e.InnerException is not None:
                        msg = str(e.InnerException.Message)
                except Exception:
                    pass
                print(f"  ! 生成 {f.name} 失败：{msg.splitlines()[0][:200]}")
                rc = 1

        # 哈希闸：块内容必须真的变了（防"工具说 success、块没动"）
        after_hashes = {}
        if before and not args.dry_run:
            print("\n== 哈希闸（改前 → 改后）==")
            unchanged = []
            src_of = {nm: f for f, bs in plan for _k, nm in bs}
            for f, bs in work_plan:
                for k, name in bs:
                    b = find_block(plc, name)
                    if b is None:
                        print(f"  ! {name} 生成后找不到")
                        rc = 1
                        continue
                    try:
                        after = block_hash(b)
                    except Exception as e:
                        print(f"  ! 改后导出 {name} 失败：{str(e).splitlines()[0][:120]}")
                        continue
                    if after:
                        after_hashes[name] = {"hash": after,
                                              "fp": fp_of(b, mods),
                                              "src": sha_of(src_of.get(name, f))}
                    old = before.get(name)
                    if old is None:
                        print(f"  + {name}: 新块 {after}")
                    elif after is None:
                        print(f"  ? {name}: 算不出改后哈希")
                    elif after == old:
                        print(f"  = {name}: {old} **未变**")
                        unchanged.append(name)
                    else:
                        print(f"  ~ {name}: {old} → {after}")
            if unchanged:
                print(f"\n[{len(unchanged)} 个块内容没变：{', '.join(unchanged)}]")
                if not args.allow_unchanged:
                    print("  → 多半是源没更新/生成没生效；确认无误可加 --allow-unchanged")
                    rc = 2

        # 校验：导出每个块看代码
        if (args.expect or args.show_export) and not args.dry_run:
            print("\n== 导出校验 ==")
            for f, bs in work_plan:
                for k, name in bs:
                    b = find_block(plc, name)
                    if b is None:
                        print(f"  ! {name} 生成后找不到")
                        rc = 1
                        continue
                    try:
                        if export_and_check(b, args.expect, args.show_export) is False:
                            rc = 1
                    except Exception as e:
                        print(f"  ! 导出 {name} 失败：{str(e).splitlines()[0][:160]}")

        if not args.no_compile and not args.dry_run:
            print("\n== 编译 ==")
            # 有限次重试：TIA 偶发地把"还没准备好"报成 Error，第二次就好；
            # 但必须有上限，否则失败时会把时间全烧在重试上。
            state, nerr = "?", 0
            for attempt in range(1, args.max_compile + 1):
                with bc.step(f"Compile(PLC) #{attempt}"):
                    state, nerr = compile_plc(plc, mods["ICompilable"])
                if not nerr and "Error" not in state:
                    break
                if attempt < args.max_compile:
                    print(f"  第 {attempt}/{args.max_compile} 次没过，1.5 s 后重试")
                    time.sleep(1.5)
            else:
                print(f"  已试满 {args.max_compile} 次仍不过（--max-compile 可调）")
            if nerr or "Error" in state:
                rc = 1

        if not args.dry_run and not args.no_save:
            project.Save()
            print("\n已保存工程")

        # 指纹要在**编译之后**再取一次（编译会改 Code/ProgramCode 指纹，
        # 编译前记的值下次比对必然对不上，快速通道就永远不触发）
        if after_hashes and rc == 0 and not args.dry_run:
            for f, bs in work_plan:
                for _k, nm in bs:
                    b = find_block(plc, nm)
                    if b is not None and nm in after_hashes:
                        after_hashes[nm]["fp"] = fp_of(b, mods)

        # 成功才更新记录：失败时保留旧记录，下次还能看出"项目被改过"
        if after_hashes and rc == 0:
            merged = dict(store)
            merged.update(after_hashes)
            save_store(store_path, merged)
            print(f"已记录 {len(merged)} 个块哈希 → {store_path}")
    finally:
        try:
            if project is not None:
                project.Close()
        except Exception:
            pass
        try:
            tia.Dispose()
        except Exception:
            pass
    return rc


if __name__ == "__main__":
    sys.exit(main())
