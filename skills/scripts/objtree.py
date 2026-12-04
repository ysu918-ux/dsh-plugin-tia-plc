#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""对象树遍历：从项目 → 设备 → 插槽 → 软件 → 块组/块、类型、标签表、外部源，一层层走一遍。

和"导出全部块"的区别：
  这是**只读枚举**，一次 IPC 拿一个节点，不落盘、不编译。适合先摸清工程结构、
  找块在哪个组、数标签、给别的脚本当索引。

坏节点不中断（这是关键）：
  Openness 在大工程上经常"某一块取属性就抛"，或者对象已被释放（TIA 重开过）。
  本脚本每个节点单独 try，出错的节点记成 `"error": "..."` 并**继续走兄弟节点**，
  最后统一列在 `errors` 里。所以哪怕树是残缺的，你也能看到它残在哪、为什么残。

用法：
  python tools/openness/objtree.py --project <x.ap21> [--device PLC_1] [--depth N]
                                   [--json out.json] [--no-tags] [--quiet]
                                   [--no-cache] [--refresh] [--ttl 3600] [--watchdog 180]
  python tools/openness/objtree.py --self-test     # 不连 TIA 的遍历/缓存逻辑自检

输出两种：
  默认打印缩进树（`PLC_1 [Device]` / `+ Main [OB]` …），末尾给计数与错误清单；
  `--json` 另存完整结构（含每个节点的属性），给后续脚本当索引。

缓存：默认开。key 带工程文件 mtime/size（见 `cache.py`），工程一保存就自动失效。
刚写完块还没保存、或者在查"工具说成功但没变"这类问题，用 `--no-cache`。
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


def _portal_dirs() -> tuple[str, str]:
    """找 Openness 程序集目录：环境变量 > 常见路径 > C–H 盘 Program Files。"""
    env_api = os.environ.get("TIA_API")
    env_bin = os.environ.get("TIA_BIN")
    if env_api and env_bin:
        return env_api, env_bin
    roots = [os.environ.get(k, "") for k in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432")]
    cands: list[Path] = []
    for r in roots:
        if r:
            cands.append(Path(r) / "Siemens" / "Automation")
    for drive in "CDEFGH":
        cands.append(Path(f"{drive}:/Program Files/Siemens/Automation"))
    found: list[Path] = []
    for base in cands:
        if base.is_dir():
            for sub in base.glob("Portal V*"):
                api = sub / "PublicAPI"
                if api.is_dir():
                    found.append(sub)
    if not found:
        raise SystemExit("找不到 TIA Portal 的 PublicAPI 目录；用 TIA_API / TIA_BIN 指定。")

    def ver(p: Path) -> tuple:
        s = p.name.replace("Portal V", "")
        try:
            return tuple(int(x) for x in s.split("."))
        except ValueError:
            return (0,)

    portal = max(found, key=ver)
    apis = sorted((portal / "PublicAPI").glob("V*"), key=lambda p: ver(p))
    api_dir = apis[-1] if apis else None
    if api_dir is None or not (api_dir / "net48").is_dir():
        raise SystemExit(f"{portal} 下没有 PublicAPI/V*/net48")
    bin_dir = portal / "Bin" / "PublicAPI"
    return str(api_dir / "net48"), str(bin_dir)


def load_openness():
    api, bin_ = _portal_dirs()
    sys.path.append(api)
    sys.path.append(bin_)
    import clr  # noqa: F401
    clr.AddReference(os.path.join(bin_, "Siemens.Engineering.Contract.dll"))
    clr.AddReference(os.path.join(api, "Siemens.Engineering.Base.dll"))
    clr.AddReference(os.path.join(api, "Siemens.Engineering.Step7.dll"))
    from Siemens.Engineering import TiaPortal, TiaPortalMode
    from Siemens.Engineering.HW.Features import SoftwareContainer
    from Siemens.Engineering.SW import PlcSoftware
    return dict(TiaPortal=TiaPortal, TiaPortalMode=TiaPortalMode,
                SoftwareContainer=SoftwareContainer, PlcSoftware=PlcSoftware)


# ---------------------------------------------------------------- 遍历核心
def _msg(exc: BaseException) -> str:
    text = str(exc).splitlines()
    head = text[0][:160] if text else ""
    return f"{type(exc).__name__}: {head}" if head else type(exc).__name__


class Walk:
    """走树的人：负责记 errors、计数、限深。所有属性访问都过 _get。"""

    def __init__(self, mods, depth: int = 0, tags: bool = True):
        self.mods = mods
        self.depth = depth
        self.tags = tags
        self.errors: list[list[str]] = []
        self.counts = {"devices": 0, "items": 0, "software": 0, "blocks": 0, "types": 0,
                       "tag_tables": 0, "tags": 0, "sources": 0}

    def err(self, path: str, exc: BaseException) -> None:
        self.errors.append([path, _msg(exc)])

    def _get(self, obj, attr: str, path: str, default=None):
        try:
            return getattr(obj, attr)
        except Exception as exc:                     # noqa: BLE001
            self.err(f"{path}.{attr}", exc)
            return default

    def _iter(self, obj, attr: str, path: str) -> list:
        coll = self._get(obj, attr, path)
        if coll is None:
            return []
        try:
            return list(coll)
        except Exception as exc:                     # noqa: BLE001
            self.err(f"{path}.{attr}[]", exc)
            return []

    def _too_deep(self, level: int) -> bool:
        return bool(self.depth) and level > self.depth

    # -- 项目
    def project(self, project) -> dict:
        name = self._get(project, "Name", "project", "?")
        node = {"kind": "Project", "name": name, "children": []}
        devices = self._iter(project, "Devices", f"Project({name})")
        node["meta"] = {"device_count": len(devices)}
        for dev in devices:
            self.counts["devices"] += 1
            node["children"].append(self.device(dev, 1))
        return node

    # -- 设备
    def device(self, dev, level: int) -> dict:
        name = self._get(dev, "Name", "Device", "?")
        node = {"kind": "Device", "name": name, "meta": {}, "children": []}
        node["meta"]["type"] = self._get(dev, "TypeIdentifier", f"Device({name})", "")
        for it in self._iter(dev, "DeviceItems", f"Device({name})"):
            self.counts["items"] += 1
            node["children"].append(self.item(it, f"Device({name})", level + 1))
        return node

    # -- 插槽
    def item(self, it, path: str, level: int) -> dict:
        name = self._get(it, "Name", path, "?")
        node = {"kind": "DeviceItem", "name": name, "meta": {}, "children": []}
        node["meta"]["type"] = self._get(it, "TypeIdentifier", f"{path}/{name}", "")
        node["meta"]["slot"] = str(self._get(it, "PositionNumber", f"{path}/{name}", ""))
        software = self.software_of(it, f"{path}/{name}")
        if software is not None:
            self.counts["software"] += 1
            node["children"].append(self.plc(software, level + 1))
        if not self._too_deep(level):
            for sub in self._iter(it, "DeviceItems", f"{path}/{name}"):
                self.counts["items"] += 1
                node["children"].append(self.item(sub, f"{path}/{name}", level + 1))
        return node

    def software_of(self, item, path: str):
        try:
            svc = item.GetService[self.mods["SoftwareContainer"]]()
        except Exception:                            # noqa: BLE001  —— 非软件插槽是常态
            return None
        if svc is None:
            return None
        return self._get(svc, "Software", path, None)

    # -- PLC 软件
    def plc(self, plc, level: int) -> dict:
        name = self._get(plc, "Name", "PlcSoftware", "?")
        node = {"kind": "PlcSoftware", "name": name, "meta": {}, "children": []}
        node["meta"]["type"] = type(plc).__name__
        if not self._too_deep(level):
            # Openness 里这三个根的属性名是 *Group 结尾（不是 Blocks/Types/TagTables）
            for key, fn in (("BlockGroup", self.block_group),
                            ("TypeGroup", self.type_group),
                            ("TagTableGroup", self.tag_group)):
                root = self._get(plc, key, f"Plc({name})")
                if root is None:
                    continue
                if key == "BlockGroup":
                    node["children"].append(fn(root, f"Plc({name})", level + 1))
                else:
                    node["children"].extend(fn(root, f"Plc({name})", level + 1))
            grp = self._get(plc, "ExternalSourceGroup", f"Plc({name})")
            if grp is not None:
                for src in self._iter(grp, "ExternalSources", f"Plc({name})/Sources"):
                    self.counts["sources"] += 1
                    node["children"].append({"kind": "ExternalSource",
                                             "name": self._get(src, "Name", "src", "?"),
                                             "meta": {}, "children": []})
        return node

    # -- 块组（递归）
    def block_group(self, grp, path: str, level: int) -> dict:
        name = self._get(grp, "Name", path, "Blocks")
        node = {"kind": "BlockGroup", "name": name or "Blocks", "meta": {}, "children": []}
        if self._too_deep(level):
            return node
        for b in self._iter(grp, "Blocks", f"{path}/{name}"):
            self.counts["blocks"] += 1
            bname = self._get(b, "Name", f"{path}/{name}", "?")
            node["children"].append({
                "kind": "Block", "name": bname, "children": [],
                "meta": {
                    "number": str(self._get(b, "Number", f"{path}/{bname}", "")),
                    "language": str(self._get(b, "ProgrammingLanguage", f"{path}/{bname}", "")),
                    "consistent": str(self._get(b, "IsConsistent", f"{path}/{bname}", "")),
                    "type": type(b).__name__,
                }})
        for g in self._iter(grp, "Groups", f"{path}/{name}"):
            node["children"].append(self.block_group(g, f"{path}/{name}", level + 1))
        return node

    # -- 类型（UDT）
    def type_group(self, grp, path: str, level: int) -> list[dict]:
        nodes: list[dict] = []
        gname = self._get(grp, "Name", path, "Types") or "Types"
        node = {"kind": "TypeGroup", "name": gname, "meta": {}, "children": []}
        for t in self._iter(grp, "Types", f"{path}/{gname}"):
            self.counts["types"] += 1
            tname = self._get(t, "Name", f"{path}/{gname}", "?")
            node["children"].append({"kind": "PlcType", "name": tname, "children": [],
                                     "meta": {"number": str(self._get(t, "Number", tname, ""))}})
        nodes.append(node)
        if not self._too_deep(level):
            for g in self._iter(grp, "Groups", f"{path}/{gname}"):
                nodes.extend(self.type_group(g, f"{path}/{gname}", level + 1))
        return nodes

    # -- 标签表
    def tag_group(self, grp, path: str, level: int) -> list[dict]:
        nodes: list[dict] = []
        gname = self._get(grp, "Name", path, "TagTables") or "TagTables"
        node = {"kind": "TagTableGroup", "name": gname, "meta": {}, "children": []}
        for tbl in self._iter(grp, "TagTables", f"{path}/{gname}"):
            self.counts["tag_tables"] += 1
            tname = self._get(tbl, "Name", f"{path}/{gname}", "?")
            tnode = {"kind": "TagTable", "name": tname, "meta": {}, "children": []}
            if self.tags:
                taglist = self._iter(tbl, "Tags", f"{path}/{tname}")
                tnode["meta"]["tag_count"] = len(taglist)
                for tg in taglist:
                    self.counts["tags"] += 1
                    tnode["children"].append({
                        "kind": "Tag", "name": self._get(tg, "Name", tname, "?"),
                        "children": [], "meta": {
                            "type": str(self._get(tg, "DataTypeName", tname, "")),
                            "addr": str(self._get(tg, "LogicalAddress", tname, "")),
                        }})
            node["children"].append(tnode)
        nodes.append(node)
        if not self._too_deep(level):
            for g in self._iter(grp, "Groups", f"{path}/{gname}"):
                nodes.extend(self.tag_group(g, f"{path}/{gname}", level + 1))
        return nodes


# ---------------------------------------------------------------- 输出
_ICON = {"Project": "#", "Device": "=", "DeviceItem": "+", "PlcSoftware": "*",
         "BlockGroup": "/", "Block": "-", "TypeGroup": "/", "PlcType": "T",
         "TagTableGroup": "/", "TagTable": "t", "Tag": ".", "ExternalSource": "s"}


def render(node: dict, indent: int = 0, out: list[str] | None = None) -> list[str]:
    out = [] if out is None else out
    mark = _ICON.get(node["kind"], "?")
    meta = node.get("meta") or {}
    brief = " ".join(f"{k}={v}" for k, v in meta.items() if v not in ("", None))
    out.append(f"{'  ' * indent}{mark} {node['name']} [{node['kind']}]"
               + (f"  ({brief})" if brief else ""))
    for ch in node.get("children") or []:
        render(ch, indent + 1, out)
    return out


def filter_device(tree: dict, device: str) -> dict:
    if not device:
        return tree
    keep = [c for c in tree["children"] if c["name"] == device]
    tree = dict(tree, children=keep or tree["children"])
    return tree


def run(a) -> int:
    mods = load_openness()
    sys.path.insert(0, str(HERE))
    import cache as C
    from bc import Breadcrumb

    bc = Breadcrumb(watchdog=a.watchdog) if a.watchdog else Breadcrumb(clear=True)
    project_path = Path(a.project).resolve()

    key = None
    if a.cache:
        # 原来写的是 `and not a.refresh`：带 --refresh 时 key 恒为 None，算完从不写缓存，
        # 帮助里承诺的"重算后覆盖"从未发生（2026-11-30 修）。
        key = C.project_key(project_path, "objtree", device=a.device or "",
                            depth=a.depth, tags=a.tags)
        if not a.refresh:
            hit = C.get(key, ttl=a.ttl)
            if hit is not None:
                print(f"缓存命中（工程未变）：{hit.get('generated', '')}")
                return emit(hit, a, cached=True)

    from System.IO import FileInfo
    t0 = time.time()
    with bc.step("new TiaPortal(WithoutUserInterface)"):
        tia = mods["TiaPortal"](mods["TiaPortalMode"].WithoutUserInterface)
    try:
        with bc.step(f"Projects.Open {project_path.name}"):
            project = tia.Projects.Open(FileInfo(str(project_path)))
        walker = Walk(mods, depth=a.depth, tags=a.tags)
        with bc.step("walk project tree"):
            tree = walker.project(project)
        tree = filter_device(tree, a.device)
        data = {
            "generated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "project": str(project_path),
            "project_name": tree["name"],
            "device_filter": a.device or "",
            "depth": a.depth,
            "tags": a.tags,
            "elapsed_sec": round(time.time() - t0, 2),
            "counts": walker.counts,
            "errors": walker.errors,
            "tree": tree,
        }
        if key:
            C.put(key, data, meta={"project": str(project_path), "op": "objtree"})
    finally:
        try:
            with bc.step("Dispose TIA"):
                tia.Dispose()
        except Exception as exc:                     # noqa: BLE001
            print(f"（Dispose 失败，可忽略：{type(exc).__name__}）", file=sys.stderr)
    return emit(data, a, cached=False)


def emit(data: dict, a, cached: bool) -> int:
    c = data.get("counts") or {}
    if not a.quiet:
        for line in render(data["tree"]):
            print(line)
        print()
        print(f"设备 {c.get('devices', 0)} · 插槽 {c.get('items', 0)} · 软件 {c.get('software', 0)}"
              f" · 块 {c.get('blocks', 0)} · 类型 {c.get('types', 0)}"
              f" · 标签表 {c.get('tag_tables', 0)} · 标签 {c.get('tags', 0)}"
              f" · 外部源 {c.get('sources', 0)}")
        kind = "缓存副本" if cached else "实时遍历"
        print(f"耗时 {data.get('elapsed_sec', '?')} s（{kind}）")
        if data.get("errors"):
            print(f"\n坏节点 {len(data['errors'])} 个（已跳过，树是残缺的）：")
            for path, msg in data["errors"][:20]:
                print(f"  ! {path}：{msg}")
    if a.json:
        out = Path(a.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已写 {out}（{out.stat().st_size / 1024:.1f} KiB）")
    return 1 if data.get("errors") else 0


def self_test() -> int:
    """不连 TIA：用假对象走一遍遍历逻辑 + 渲染 + 限深。"""
    class Fake:
        def __init__(self, name, **kw):
            self.Name = name
            for k, v in kw.items():
                setattr(self, k, v)

    class Boom:
        Name = "Boom"

        @property
        def Blocks(self):
            raise RuntimeError("模拟对象已释放")

    mods = {"SoftwareContainer": object}
    w = Walk(mods, depth=0, tags=True)
    grp = Fake("Main", Blocks=[Fake("FB_A", Number=1, ProgrammingLanguage="LAD", IsConsistent=True)],
               Groups=[])
    g2 = Fake("Sub", Blocks=[Fake("FC_X", Number=2, ProgrammingLanguage="SCL", IsConsistent=False)],
              Groups=[])
    grp.Groups = [g2]
    node = w.block_group(grp, "Plc(T)/Blocks", 0)
    lines = render({"kind": "BlockGroup", "name": "Blocks", "children": [node], "meta": {}})
    flat = "\n".join(lines)
    assert "FB_A" in flat and "FC_X" in flat, "嵌套组里的块必须都出现"
    assert w.counts["blocks"] == 2, w.counts
    # 坏节点：抛异常也要继续，并被记下来
    bad = w.block_group(Boom(), "Plc(T)/Blocks", 0)
    assert w.errors and "RuntimeError" in w.errors[0][1], w.errors
    assert bad["children"] == [], "坏组应退化成空组"
    # 限深：depth=1 时本层块要收，子组不再进
    w2 = Walk(mods, depth=1, tags=False)
    deep = w2.block_group(grp, "Plc(T)/Blocks", 1)
    kinds = [c["kind"] for c in deep["children"]]
    assert "Block" in kinds, f"本层块应当收进来：{kinds}"
    subs = [c for c in deep["children"] if c["kind"] == "BlockGroup"]
    assert subs and all(c["children"] == [] for c in subs), "到深了：子组只留名字，不展开"
    print("遍历自检：嵌套组/坏节点/限深 全部通过")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="TIA 工程对象树遍历（只读，坏节点不中断）")
    ap.add_argument("--project", help=".ap21 / .ap20 路径")
    ap.add_argument("--device", default="", help="只看这台设备（其余设备遍历跳过）")
    ap.add_argument("--depth", type=int, default=0, help="最大深度，0=不限")
    ap.add_argument("--json", default="", help="把完整结构写到这个 json")
    ap.add_argument("--no-tags", dest="tags", action="store_false", help="不枚举标签（大工程省时间）")
    ap.add_argument("--quiet", action="store_true", help="不打印树，只写 json")
    ap.add_argument("--no-cache", dest="cache", action="store_false", help="不用缓存")
    ap.add_argument("--refresh", action="store_true", help="忽略旧缓存，重算后覆盖")
    ap.add_argument("--ttl", type=float, default=3600.0, help="缓存有效期秒")
    ap.add_argument("--watchdog", type=float, default=180.0, help="单次调用超时硬退出，0=关")
    ap.add_argument("--self-test", action="store_true", help="不连 TIA 的逻辑自检")
    a = ap.parse_args(argv)
    if a.self_test:
        return self_test()
    if not a.project:
        ap.error("要么给 --project，要么用 --self-test")
    return run(a)


if __name__ == "__main__":
    sys.exit(main())
