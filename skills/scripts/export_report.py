# -*- coding: utf-8 -*-
"""离线导出工程清单：块表 + 变量表 + IO 地址，生成 Markdown 与 CSV。

为什么要有它：交付文档里的"块清单 / 变量表 / IO 表"以前是手写的，
手写就会漏、会跟工程不一致。这里直接从 .ap21 读出来。

用法：
  python export_report.py --project <ap21> --device PLC_1 [--out <目录>]
                          [--title 工程清单]

输出：
  <out>/工程清单.md     块表 + 变量表 + IO 表（人看）
  <out>/blocks.csv      块清单（Excel 看）
  <out>/tags.csv        变量清单（Excel 看）
  <out>/io.csv          只含 %I/%Q 的地址清单

注意：无界面打开工程，TIA 界面里不能已经打开同一个工程。
"""
from __future__ import annotations

import argparse
import csv
import os

def _env(name):
    """先读进程环境，再读当前用户的注册表环境变量。

    setx 只写注册表，已经在跑的宿主（DSH / 编辑器 / MCP）拿不到新值，表现为
    "明明设了 TIA_BRIDGE_DIR，脚本还是往包里写"。Windows 上补一次注册表查询即可。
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


import sys
from pathlib import Path

# Openness 目录不写死：TIA_PORTAL_DIR > 常见安装位置 > V21 默认候选（见 tia_paths.py）
_HERE = Path(__file__).resolve().parent
for _p in (_HERE, _HERE.parent, _HERE.parent.parent):
    if (_p / "tia_paths.py").is_file():
        sys.path.insert(0, str(_p))
        break
else:
    sys.path.insert(0, str(_HERE))
from tia_paths import portal_api_bin  # noqa: E402

API, BIN = portal_api_bin()


def _workspace_root() -> Path:
    """找 bridge 工作区根，不写死机器路径。

    顺序：TIA_BRIDGE_DIR > 祖先里名为 bridge 的目录 > 祖先里同时有 tools/ 与 work/ 的目录
          > 本文件所在目录（兜底）。
    """
    env = _env("TIA_BRIDGE_DIR")
    if env:
        return Path(env).expanduser().resolve()
    here = Path(__file__).resolve()
    for anc in here.parents:
        if anc.name.lower() == "bridge":
            return anc
        if (anc / "tools").is_dir() and (anc / "work").is_dir():
            return anc
    return here.parent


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
    from System.IO import DirectoryInfo, FileInfo
    return dict(FileInfo=FileInfo, TiaPortal=TiaPortal, TiaPortalMode=TiaPortalMode,
                SoftwareContainer=SoftwareContainer, PlcSoftware=PlcSoftware,
                DirectoryInfo=DirectoryInfo,
                OpenMode=getattr(__import__("Siemens.Engineering", fromlist=["OpenMode"]),
                                  "OpenMode"))


def _txt(o):
    """多语言文本取其条目（优先中文），没有内容就返回空串。

    注意：`MultilingualTextItem` 的成员是 `Language` + `Text`（不是 Culture），
    而且 `str(MultilingualText)` 只会给出类型名——必须遍历 `Items`。
    """
    if o is None:
        return ""
    items = getattr(o, "Items", None)
    if items is not None:
        try:
            alts = list(items)
        except Exception:
            alts = []
        first = ""
        for it in alts:
            txt = (str(getattr(it, "Text", "")) or "").strip()
            if not txt:
                continue
            lang = str(getattr(getattr(it, "Language", None), "Name", "") or "")
            if lang.lower().startswith("chinese") or "zh" in lang.lower():
                return txt
            first = first or txt
        return first
    try:
        return str(o.ToString())
    except Exception:
        return str(o)


def walk_items(items):
    for it in items:
        yield it
        for sub in walk_items(it.DeviceItems):
            yield sub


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
            if isinstance(svc.Software, PlcSoftware):
                return svc.Software
    raise SystemExit(f"工程里找不到设备 {device_name} 的 PLC 软件")


def walk_groups(group, prefix=""):
    name = prefix if not group.Name else (prefix + "/" + group.Name if prefix else group.Name)
    yield name, group
    for g in group.Groups:
        yield from walk_groups(g, name)


_SAFETY_CACHE = {}


def safety_sig(block):
    """F 块的安全签名（T047）。不是 F 块 / 取不到，返回空串——**空串是合法状态**，
    不能当失败（官方：PlcChecksumProvider.Checksum 未编译或编译后改动也会是空）。"""
    mods = globals().get("_MODS") or {}
    prov = mods.get("SafetySignatureProvider")
    if prov is None:
        return ""
    try:
        svc = block.GetService[prov]()
    except Exception:
        return ""
    for attr in ("Signature", "CurrentSignature", "SafetySignature"):
        try:
            val = getattr(svc, attr)
            if val:
                return str(val)[:16]
        except Exception:
            continue
    try:
        return str(svc.GetSignatures()[0])[:16]
    except Exception:
        return ""


def collect_blocks(plc):
    rows = []
    for gpath, grp in walk_groups(plc.BlockGroup, ""):
        for b in grp.Blocks:
            rows.append(dict(
                group=(gpath.replace("程序块", "").replace("Program blocks", "").strip("/")
                       or "(根)"),
                name=b.Name,
                number=getattr(b, "Number", ""),
                kind=type(b).__name__.replace("Plc", "").replace("Block", "") or type(b).__name__,
                language=str(getattr(b, "ProgrammingLanguage", "")),
                modified=str(getattr(b, "ModifiedDate", ""))[:19],
                safety=safety_sig(b),
            ))
    return sorted(rows, key=lambda r: (r["group"], r["name"]))


def collect_tags(plc):
    rows = []
    for gpath, grp in walk_groups(plc.TagTableGroup, ""):
        for table in grp.TagTables:
            for t in table.Tags:
                addr = str(getattr(t, "LogicalAddress", "") or "")
                rows.append(dict(
                    table=gpath.replace("PLC tags", "").strip("/") or "(默认变量表)",
                    name=t.Name,
                    type=str(getattr(t, "DataTypeName", "")),
                    address=addr,
                    comment=_txt(t.Comment).replace("\n", " "),
                ))
    return sorted(rows, key=lambda r: (r["table"], r["address"], r["name"]))


def md_table(head, rows, budget, csv_name, fmt) -> list[str]:
    """超过预算就整表省略（不截断）——截断过的表看起来像全量，比没有更危险。"""
    if budget and len(rows) > budget:
        return [f"> 本表 {len(rows)} 行，超过预算 {budget}，**已整表省略**（完整数据见 `{csv_name}`）。", ""]
    out = [head[0], head[1]]
    out += [fmt(r) for r in rows]
    return out


def write_csv(path: Path, rows, cols):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c, "") for c in cols})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    ap.add_argument("--device", default="PLC_1")
    ap.add_argument("--out", default="")
    ap.add_argument("--title", default="工程清单")
    ap.add_argument("--budget", type=int, default=400,
                    help="markdown 每张表的行数预算；超过就整表省略（0 = 不限），CSV 永远全量")
    a = ap.parse_args()

    proj = Path(a.project).resolve()   # Openness 不吃相对路径
    if a.out:
        out = Path(a.out)
    else:
        # 默认交付目录：TIA_BRIDGE_DIR > 最近的 bridge 工作区 > 包内 work/交付
        _base = _workspace_root()
        out = (_base / "交付" if (_base / "交付").is_dir()
               else _base / "work" / "交付") / proj.parent.name
    out.mkdir(parents=True, exist_ok=True)

    O = load_openness()
    with O["TiaPortal"](O["TiaPortalMode"].WithoutUserInterface) as portal:
        project = portal.Projects.Open(O["FileInfo"](str(proj)))
        try:
            try:
                from Siemens.Engineering.Safety import SafetySignatureProvider  # noqa: F401
                globals()["_MODS"] = {"SafetySignatureProvider": SafetySignatureProvider}
            except Exception as e:
                print(f"! 取不到 SafetySignatureProvider（{str(e).splitlines()[0][:80]}），F 签名列留空")
            plc = find_plc(project, a.device)
            blocks = collect_blocks(plc)
            tags = collect_tags(plc)
        finally:
            project.Close()

    io_rows = [t for t in tags if t["address"].startswith("%I") or t["address"].startswith("%Q")]

    write_csv(out / "blocks.csv", blocks,
              ["group", "name", "number", "kind", "language", "modified", "safety"])
    write_csv(out / "tags.csv", tags, ["table", "name", "type", "address", "comment"])
    write_csv(out / "io.csv", io_rows, ["table", "name", "type", "address", "comment"])

    lines = [f"# {a.title}", ""]
    lines += [f"- 工程：`{proj}`", f"- 设备：`{a.device}`",
              f"- 导出时间：{__import__('datetime').datetime.now():%Y-%m-%d %H:%M}",
              f"- 统计：块 {len(blocks)} 个 / 变量 {len(tags)} 个（其中 IO 地址 {len(io_rows)} 个）", ""]

    lines += ["## 一、块清单", ""]
    lines += md_table(["| 分组 | 名称 | 号 | 类型 | 语言 | 修改时间 | F 签名 |",
                       "|---|---|---|---|---|---|---|"],
                      blocks, a.budget, "blocks.csv",
                      lambda b: (f"| {b['group']} | `{b['name']}` | {b['number']} | {b['kind']} "
                                 f"| {b['language']} | {b['modified']} | {b['safety'] or '—'} |"))
    f_blocks = [b for b in blocks if b.get("safety")]
    lines += ["", f"> 安全程序：**{len(f_blocks)} 个 F 块**（签名非空）。"
              "空签名是合法状态（未编译/编译后又改动），不能判失败；"
              "要确认安全程序没被改过，看这里签名前后是否一致。" if f_blocks
              else "> 安全程序：本工程**没有 F 块**（全部签名为空，属正常）。"]
    lines += ["", "## 二、变量表", ""]
    lines += md_table(["| 表 | 名称 | 类型 | 地址 | 注释 |", "|---|---|---|---|---|"],
                      tags, a.budget, "tags.csv",
                      lambda t: (f"| {t['table']} | `{t['name']}` | {t['type']} | {t['address']} "
                                 f"| {t['comment']} |"))
    lines += ["", "## 三、IO 地址（%I / %Q）", ""]
    lines += md_table(["| 表 | 名称 | 类型 | 地址 |", "|---|---|---|---|"],
                      io_rows, a.budget, "io.csv",
                      lambda t: f"| {t['table']} | `{t['name']}` | {t['type']} | {t['address']} |")
    (out / "工程清单.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(f"块 {len(blocks)} 个 / 变量 {len(tags)} 个 / IO {len(io_rows)} 个"
          f"（markdown 预算 {a.budget or '不限'} 行/表，CSV 全量）")
    for f in ("工程清单.md", "blocks.csv", "tags.csv", "io.csv"):
        print("  ->", out / f)


if __name__ == "__main__":
    main()
