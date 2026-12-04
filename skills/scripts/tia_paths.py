#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""tia_paths.py — 找 TIA Portal Openness 的 PublicAPI 目录，不写死任何一台机器的盘符。

为什么要这个：以前 export_report / hardware_snapshot / update_blocks 三个脚本里
写死了 r"D:...Portal V21..." 这样的完整路径，换台机器（或 TIA
装在 D 盘）就 import 失败，而报错信息是一串看不懂的 CLR 异常。

查找顺序：
  1. 环境变量 TIA_PORTAL_DIR —— 直接指到 "…\\Portal V21" 这一层（最高优先）
  2. %ProgramFiles% / %ProgramFiles(x86)% 下的 Siemens\\Automation
  3. 其它常见盘（C–H）的 Program Files\\Siemens\\Automation
  4. 以上都没有：返回按 V21 猜的路径，让调用方在 import 时报出可读的错

用法：
    import sys, pathlib
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
    from tia_paths import portal_api_bin
    API, BIN = portal_api_bin()          # 两个字符串，可直接 append 进 sys.path

只读，不改任何东西。
"""
from __future__ import annotations

import os
import re

__all__ = ["portal_dirs", "portal_api_bin", "bridge_root"]

_VERS_HINT = ("V21", "V20", "V19", "V18")   # 仅作物证注释：真实版本号一律由目录名正则解析


def _automation_roots() -> list[str]:
    """所有可能存在 Siemens\\Automation 的目录（去重、保序）。"""
    roots: list[str] = []
    env_dir = os.environ.get("TIA_PORTAL_DIR")
    if env_dir:
        _p = os.path.normpath(env_dir)
        _up = os.path.dirname(_p)
        if os.path.basename(_up).lower() == "automation":
            _up = os.path.dirname(_up)
        roots.append(_up)   # 从 …\Portal V21 退一层
    for key in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        base = os.environ.get(key)
        if base:
            roots.append(base)
    for letter in "CDEFGH":
        base = f"{letter}:/Program Files"
        if os.path.isdir(base):
            roots.append(base)
    out, seen = [], set()
    for r in roots:
        k = os.path.normcase(os.path.normpath(r))
        if k not in seen and os.path.isdir(r):
            seen.add(k)
            out.append(r)
    return out


def _version_key(path: str) -> tuple:
    m = re.search(r"V(\d+)", os.path.basename(path))
    return (int(m.group(1)) if m else 0, path)


def portal_dirs() -> list[str]:
    """返回所有找到的 "…\\Portal Vxx" 安装目录，新的在前。"""
    found: list[str] = []
    env_dir = os.environ.get("TIA_PORTAL_DIR")
    if env_dir and os.path.isdir(env_dir):
        found.append(env_dir.rstrip("\\/"))
    for base in _automation_roots():
        auto = os.path.join(base, "Siemens", "Automation")
        if not os.path.isdir(auto):
            continue
        try:
            names = os.listdir(auto)
        except OSError:
            continue
        for n in names:
            p = os.path.join(auto, n)
            if n.lower().startswith("portal") and os.path.isdir(p):
                found.append(p)
    out, seen = [], set()
    for p in sorted(found, key=_version_key, reverse=True):
        k = os.path.normcase(os.path.normpath(p))
        if k not in seen:
            seen.add(k)
            out.append(os.path.normpath(p))
    return out


def portal_api_bin() -> tuple[str, str]:
    """返回 (PublicAPI 的 net48 目录, Bin\\PublicAPI 目录)。

    两个都是字符串，调不通时也返回"最像"的候选，由调用方报错——本函数不抛异常。
    """
    for p in portal_dirs():
        api = os.path.join(p, "PublicAPI")
        if not os.path.isdir(api):
            continue
        # 版本号目录（V21）优先，取最大的那个
        subs = [d for d in _safe_listdir(api) if re.fullmatch(r"V\d+", d)]
        for v in sorted(subs, key=lambda s: int(s[1:]), reverse=True):
            net = os.path.join(api, v, "net48")
            if os.path.isdir(net):
                return net, os.path.join(p, "Bin", "PublicAPI")
    base = os.environ.get("ProgramFiles") or (os.environ.get("SystemDrive", "C:") + os.sep + "Program Files")
    return (os.path.join(base, "Siemens", "Automation", "Portal V21", "PublicAPI", "V21", "net48"),
            os.path.join(base, "Siemens", "Automation", "Portal V21", "Bin", "PublicAPI"))


def bridge_root() -> str:
    """找 <bridge> 工作区根（同时含 tools/ 与 work/ 的那层），不写死盘符。

    为什么要这个：同一份脚本既放在 <bridge>\\tools\\<组>\\、又平铺放在技能包的
    scripts/ 里，`Path(__file__).parents[N]` 在这两种布局下差好几层——技能包里
    曾把"仓库根"算成 .dsh\\skills，结果把所有正常工程判成越界（2026-11-30 实测）。

    顺序：TIA_BRIDGE_DIR 环境变量 > 从本文件往上找 tools/+work/ >
    往上找 <某层>/bridge/tools 与 <某层>/bridge/work > 旧布局 parents[2]。
    """
    env = os.environ.get("TIA_BRIDGE_DIR")
    if env and os.path.isdir(env):
        return os.path.normpath(env)
    here = os.path.dirname(os.path.abspath(__file__))
    cur = here
    while True:
        if os.path.isdir(os.path.join(cur, "tools")) and os.path.isdir(os.path.join(cur, "work")):
            return cur
        sub = os.path.join(cur, "bridge")
        if os.path.isdir(os.path.join(sub, "tools")) and os.path.isdir(os.path.join(sub, "work")):
            return sub
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return os.path.dirname(os.path.dirname(here))


def _safe_listdir(p: str) -> list[str]:
    try:
        return os.listdir(p)
    except OSError:
        return []


if __name__ == "__main__":
    print("portal_dirs:", portal_dirs())
    api, bin_ = portal_api_bin()
    print("API:", api, os.path.isdir(api))
    print("BIN:", bin_, os.path.isdir(bin_))
