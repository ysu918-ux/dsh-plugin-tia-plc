#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""hardware_snapshot.py —— 硬件组态快照（进 git，能看出槽位/型号/订货号变了）

为什么不是 AML：TIA V21 的 Openness API 里**没有** `ExportHardware` / `ImportHardware`
（把 PublicAPI\V21\net48 下所有程序集的 .xml 方法表搜了一遍，零命中；
`Device` 的方法只有 ShowInEditor/Delete/GetAttribute(s)/PlugCopy/PlugMove/PlugNew…）。
社区里 AML 往返的做法基于更早版本或走 UI。所以这里退一步：**读设备树 + 读节点属性，落成文本快照**。
改槽位、换型号、换订货号、拔插模块，快照都会变，`git diff` 一眼能看出来。
**IP 与 PN 设备名取不到**（V21 没有这一步的 API，见 tools/README.md 第十四节），要记 IP 只能用 `vci_export.py --zap`。

用法：
    python tools/git/hardware_snapshot.py --project <ap21> [--out 目录] [--git] [--json]

产物（默认 <工程目录>/hw）：
    hardware.md    人看：设备 / 槽位 / 型号 / 订货号 / 固件（PN 名称与 IP 恒为空，取不到）
    hardware.json  机读：完整属性表（diff 用）
"""
import argparse
import json
import os
import subprocess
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

# 想在快照里重点呈现的属性（有就取，没有就空）
KEY_ATTRS = ["PositionNumber", "OrderNumber", "TypeName", "FirmwareVersion",
             "Classification", "IsPlugged", "ShortDesignation"]


def load_openness():
    sys.path += [API, BIN]
    import clr
    clr.AddReference(os.path.join(BIN, "Siemens.Engineering.Contract.dll"))
    for dll in ("Siemens.Engineering.Base.dll", "Siemens.Engineering.Step7.dll"):
        clr.AddReference(os.path.join(API, dll))
    from Siemens.Engineering import TiaPortal, TiaPortalMode
    from Siemens.Engineering.HW import Node
    from System.IO import FileInfo
    return TiaPortal, TiaPortalMode, Node, FileInfo


def safe(getter, default=""):
    try:
        v = getter()
        return "" if v is None else str(v)
    except Exception:
        return default


def item_row(item, path, Node, deep=False):
    row = {"path": path, "name": safe(lambda: item.Name)}
    for k in KEY_ATTRS:
        row[k] = safe(lambda k=k: item.GetAttribute(k))
    row["type_identifier"] = safe(lambda: item.TypeIdentifier)
    # 网络节点：PN 设备名 / IP
    try:
        node = item.GetService[Node]()
    except Exception:
        node = None
    if node is not None:
        row["pn_name"] = safe(lambda: node.GetAttribute("Name"))
        row["ip"] = safe(lambda: node.GetAttribute("Addresses"))
        if deep:
            row["_node_attrs"] = {a.Name: safe(lambda n=a.Name: node.GetAttribute(n))
                                  for a in node.GetAttributeInfos()}
    if deep:
        row["_attrs"] = {a.Name: safe(lambda n=a.Name: item.GetAttribute(n))
                         for a in item.GetAttributeInfos()
                         if a.Name not in ("Items", "Container", "CommentML")}
    return row


def walk(item, prefix, Node, rows, deep):
    rows.append(item_row(item, prefix, Node, deep))
    for child in item.DeviceItems:
        walk(child, f"{prefix}/{child.Name}", Node, rows, deep)


def render_md(devices, rows):
    out = ["# 硬件组态快照", "",
           "> 由 `tools/git/hardware_snapshot.py` 生成；槽位/型号/订货号/固件的变化在 `git diff` 里可见。",
           "> **PN 设备名与 IP 恒为空**：TIA V21 的 Openness 取不到（见 tools/README.md 第十四节），"
           "要留 IP 记录请用 `vci_export.py --zap` 归档。", ""]
    for d in devices:
        out.append(f"## {d['device']}")
        out.append("")
        out.append("| 路径 | 名称 | 槽位 | 型号 | 订货号 | 固件 | PN 名称 | IP |")
        out.append("|---|---|---|---|---|---|---|---|")
        for r in d["items"]:
            out.append("| {path} | {name} | {PositionNumber} | {TypeName} | {OrderNumber} | "
                       "{FirmwareVersion} | {pn_name} | {ip} |".format(**{k: r.get(k, "") for k in
                        ("path", "name", "PositionNumber", "TypeName", "OrderNumber",
                         "FirmwareVersion", "pn_name", "ip")}))
        out.append("")
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    ap.add_argument("--out", default="")
    ap.add_argument("--git", action="store_true", help="写完后在 out 目录 git add/commit")
    ap.add_argument("--deep", action="store_true", help="json 里带全部属性（含节点属性）")
    a = ap.parse_args()

    TiaPortal, TiaPortalMode, Node, FileInfo = load_openness()
    proj_path = Path(a.project).resolve()
    out = Path(a.out).resolve() if a.out else proj_path.parent / "hw"
    out.mkdir(parents=True, exist_ok=True)

    portal = TiaPortal(TiaPortalMode.WithoutUserInterface)
    try:
        project = portal.Projects.Open(FileInfo(str(proj_path)))
        devices = []
        for dev in project.Devices:
            rows = []
            walk(dev, dev.Name, Node, rows, a.deep)
            devices.append({"device": dev.Name,
                            "type": safe(lambda d=dev: d.TypeIdentifier),
                            "items": rows})
        project.Close()
    finally:
        portal.Dispose()

    (out / "hardware.json").write_text(
        json.dumps({"project": proj_path.stem, "devices": devices},
                   ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out / "hardware.md").write_text(render_md(devices, None), encoding="utf-8")

    total = sum(len(d["items"]) for d in devices)
    print(f"设备 {len(devices)} 个，节点 {total} 个 → {out}")
    if a.git:
        cmds = [["git", "init", "-q"], ["git", "add", "."],
                ["git", "-c", "user.name=tia-tools", "-c", "user.email=tia@local",
                 "commit", "-q", "-m", "hardware snapshot"]]
        for c in cmds:
            subprocess.run(c, cwd=out, check=False)
        print("已 commit")
    return 0


if __name__ == "__main__":
    sys.exit(main())
