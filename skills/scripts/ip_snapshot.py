#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ip_snapshot.py — 仿真前后给本机网卡 IP 配置拍快照 / 还原。

规矩（用户 2026-11-16 定）：用完仿真程序必须把实体网卡的 IP 恢复原状。

    python ip_snapshot.py save [--tag sim]     # 动网卡前先存一份
    python ip_snapshot.py show                 # 当前 vs 最近快照，列出差异
    python ip_snapshot.py restore [--dry-run]  # 按快照还原；默认真执行
    python ip_snapshot.py list                 # 有哪些快照

快照存 <包>/bridge/work/net/ip_<时间>_<tag>.json，
同时更新 latest.json 供 show/restore 默认使用。
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
PS1 = os.path.join(HERE, "ip_dump.ps1")
_HERE = Path(__file__).resolve().parent
for _p in (_HERE, _HERE.parent, _HERE.parent.parent):
    if (_p / "tia_paths.py").is_file():
        sys.path.insert(0, str(_p))
        break
else:
    sys.path.insert(0, str(_HERE))
from tia_paths import bridge_root  # noqa: E402

# <bridge>/work/net：不按层数数，否则平铺进技能包后快照库会另起一套（2026-11-30 实测）
STORE = os.path.join(bridge_root(), "work", "net")


def dump():
    """调用 PowerShell 取当前所有网卡的 IPv4 配置。"""
    cmd = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", PS1]
    p = subprocess.run(cmd, capture_output=True)
    txt = p.stdout.decode("utf-8", errors="replace").strip()
    if not txt:
        sys.stderr.write(p.stderr.decode("utf-8", errors="replace"))
        raise SystemExit("取网卡配置失败（PowerShell 无输出）")
    data = json.loads(txt)
    if isinstance(data, dict):
        data = [data]
    for d in data:
        for k in ("addrs", "gw", "dns"):
            if d.get(k) is None:
                d[k] = []
            elif isinstance(d[k], str):
                d[k] = [d[k]]
    return sorted(data, key=lambda d: d.get("index", 0))


def snap_view(d):
    """一条网卡记录压成可比较的字符串。"""
    return "%s | %s | %s | %s | dns=%s" % (
        d["name"],
        "DHCP" if d["dhcp"] else "静态",
        ",".join(d["addrs"]) or "-",
        ",".join(d["gw"]) or "-",
        ",".join(d["dns"]) or "-",
    )


def key(d):
    return d["name"]


def save(tag=""):
    os.makedirs(STORE, exist_ok=True)
    data = dump()
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    name = "ip_%s%s.json" % (ts, ("_" + tag) if tag else "")
    path = os.path.join(STORE, name)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"time": ts, "tag": tag, "adapters": data}, f,
                  ensure_ascii=False, indent=2)
    shutil.copyfile(path, os.path.join(STORE, "latest.json"))
    print("已存快照 %s" % path)
    for d in data:
        print("   " + snap_view(d))
    return path


def load(path=None):
    path = path or os.path.join(STORE, "latest.json")
    if not os.path.exists(path):
        raise SystemExit("没有快照：%s（先跑 save）" % path)
    with open(path, encoding="utf-8") as f:
        obj = json.load(f)
    return obj["adapters"], path


def diff(snap, cur=None):
    cur = cur if cur is not None else dump()
    curm = {key(d): d for d in cur}
    snapm = {key(d): d for d in snap}
    out = []
    for name in [d["name"] for d in snap]:
        a, b = snapm[name], curm.get(name)
        if b is None:
            out.append(("缺失", name, snap_view(a), "(网卡不在了)"))
            continue
        if snap_view(a) != snap_view(b):
            out.append(("不一致", name, snap_view(a), snap_view(b)))
    for name, b in curm.items():
        if name not in snapm:
            out.append(("新增", name, "(快照里没有)", snap_view(b)))
    return out


def prefix_to_mask(p):
    p = int(p)
    bits = (0xFFFFFFFF << (32 - p)) & 0xFFFFFFFF
    return "%d.%d.%d.%d" % ((bits >> 24) & 255, (bits >> 16) & 255,
                            (bits >> 8) & 255, bits & 255)


def restore_cmds(d):
    """把一条快照记录变成 netsh 命令列表。"""
    n = d["name"]
    if d.get("status") == "Not Present":
        return []
    cmds = []
    if d["dhcp"]:
        cmds.append(["netsh", "interface", "ipv4", "set", "address",
                     'name="%s"' % n, "source=dhcp"])
        cmds.append(["netsh", "interface", "ipv4", "set", "dnsservers",
                     'name="%s"' % n, "source=dhcp"])
        return cmds
    addrs = [a for a in d["addrs"] if not a.startswith("169.254.")] or d["addrs"]
    if not addrs:
        return cmds
    ip, pfx = addrs[0].split("/")
    c = ["netsh", "interface", "ipv4", "set", "address", 'name="%s"' % n,
         "source=static", "address=%s" % ip, "mask=%s" % prefix_to_mask(pfx)]
    if d["gw"]:
        c.append("gateway=%s" % d["gw"][0])
    c.append("store=persistent")
    cmds.append(c)
    for a in addrs[1:]:
        aip, apfx = a.split("/")
        cmds.append(["netsh", "interface", "ipv4", "add", "address",
                     'name="%s"' % n, "address=%s" % aip,
                     "mask=%s" % prefix_to_mask(apfx), "store=persistent"])
    if d["dns"]:
        cmds.append(["netsh", "interface", "ipv4", "set", "dnsservers",
                     'name="%s"' % n, "source=static",
                     "address=%s" % d["dns"][0], "register=primary"])
        for i, s in enumerate(d["dns"][1:], start=2):
            cmds.append(["netsh", "interface", "ipv4", "add", "dnsservers",
                         'name="%s"' % n, "address=%s" % s, "index=%d" % i])
    return cmds


def restore(path=None, dry_run=False, only=None):
    snap, used = load(path)
    if only:
        snap = [d for d in snap if d["name"] in only]
    todo = diff(snap)
    if not todo:
        print("当前配置已与快照一致（%s），无需还原。" % used)
        return 0
    print("待还原的网卡：")
    for kind, name, a, b in todo:
        print("  [%s] %s\n      快照: %s\n      当前: %s" % (kind, name, a, b))
    for d in snap:
        if d["name"] not in [t[1] for t in todo]:
            continue
        for c in restore_cmds(d):
            print("  " + ("[dry] " if dry_run else "") + " ".join(c))
            if not dry_run:
                p = subprocess.run(c, capture_output=True)
                if p.returncode != 0:
                    sys.stderr.write("  失败: %s\n" % p.stderr.decode("mbcs", "replace").strip())
    if dry_run:
        print("\n（dry-run，未执行）")
        return 0
    left = diff(snap)
    if left:
        print("\n还原后仍有差异：")
        for kind, name, a, b in left:
            print("  [%s] %s\n      应为: %s\n      实际: %s" % (kind, name, a, b))
        return 1
    print("\n已按快照还原，复检无差异。")
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["save", "show", "restore", "list"])
    ap.add_argument("--tag", default="")
    ap.add_argument("--file", default=None)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only", nargs="*", default=None, help="只处理指定网卡名")
    a = ap.parse_args()

    if a.action == "save":
        save(a.tag)
    elif a.action == "list":
        if not os.path.isdir(STORE):
            print("还没有快照目录 %s" % STORE)
            return
        for f in sorted(os.listdir(STORE)):
            if f.endswith(".json"):
                print(" ", f)
    elif a.action == "show":
        snap, used = load(a.file)
        print("快照: %s" % used)
        d = diff(snap)
        if not d:
            print("当前配置与快照一致。")
        for kind, name, x, y in d:
            print("  [%s] %s\n      快照: %s\n      当前: %s" % (kind, name, x, y))
    elif a.action == "restore":
        return restore(a.file, a.dry_run, a.only)


if __name__ == "__main__":
    sys.exit(main() or 0)
