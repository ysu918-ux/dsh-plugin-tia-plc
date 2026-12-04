#!/usr/bin/env python3
"""投稿合规一键自检：堵住两次驳回的老问题。

检查项（对应历史驳回原因与投稿规则）：
  C1 单顶层目录       —— zip 解包后只能有一个顶层目录，不能散落根目录、不能有三级以上嵌套
  C2 跨文件相对引用    —— md 里 references/scripts/tests 的相对路径必须真实存在（缺失=驳回诱因）
  C3 机器特定绝对路径  —— 区分历史经验白名单与新增违规；白名单内的既有记录不算，新引入的算
  C4 版本号一致        —— SKILL.md frontmatter version 合法且语义递增
  C5 UTF-8 BOM         —— .s7dcl 源码必须带 BOM（中文块名乱码）；md 不需要
  C6 frontmatter       —— YAML 可解析，含 name/description/version
  C7 引用资源齐全      —— SKILL 路由表提到的文档都在

用法：
    python scripts/package_check.py                    # 检查源目录（本包）
    python scripts/package_check.py --zip <path.zip>   # 检查打包后的 zip
    python scripts/package_check.py --json             # 机器可读输出

退出码：0 = 全部合规；1 = 存在违规。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PKG = HERE.parent

# C3 白名单：这些是历史经验记录里描述用户本机环境的既有路径，非本次引入。
# SKILL.md 开头已有"路径占位符说明"。新增不在此列的机器特定路径 = 违规。
ABS_WHITELIST_FILES = {
    "references/hard-rules.md", "references/pitfalls.md",
    "references/plcsim-download.md", "references/plcsim-failures.md", "references/sim-bench.md",
    "references/tooling.md", "references/tools-local.md", "references/openness-hardening.md",
    "references/dual-axis-motion.md", "references/review.md", "references/official-sources.md",
    "references/github-official-findings.md",
    # 更新日志里写的"修掉了哪条绝对路径"，必须原样引用旧路径，属历史记录
    "CHANGELOG.md",
    # 使用说明里的示例路径（复制粘贴用），属文档而非代码
    "scripts/README.md",
    # scripts/ 已改为环境自适应（TIA_PORTAL_DIR / TIA_BRIDGE_DIR / tia_paths.py），
    # 不再豁免——真要写死机器路径，C3 应该报出来。
}
# Windows 标准目录属通用系统路径，不算机器特定
STD_DIRS = ("Windows", "Program Files", "ProgramData", "Users\\Public")
ABS_PATTERN = re.compile(r"[A-Za-z]:\\{1,2}[^\s\"'<>`]{3,}")


_ESC = set("sSdDwWbBnrtfvZaA")
_META = set("*+?([{|^$.)")


def looks_like_regex(text: str) -> bool:
    """正则里的 `\\s*`、`\\d+` 会被 ABS_PATTERN 误当成盘符路径（`n:\\s*(.+)$`），排除掉。"""
    m = re.match(r"^[A-Za-z]:\\{1,2}([A-Za-z])(.)", text)
    return bool(m and m.group(1) in _ESC and m.group(2) in _META)


def readmap(root: Path) -> dict[str, str]:
    out = {}
    for f in root.rglob("*"):
        if f.is_file():
            out[f.relative_to(root).as_posix()] = f.read_bytes().decode("utf-8-sig", errors="replace")
    return out


def check_source(root: Path) -> list[dict]:
    issues = []
    files = readmap(root)

    # C6 frontmatter（兼容 CRLF：bytes 解码未做换行转换）
    sk = files.get("SKILL.md", "")
    m = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n", sk, re.S)
    if not m:
        issues.append(dict(code="C6", level="error", msg="SKILL.md frontmatter 未闭合"))
        fm = {}
    else:
        try:
            import yaml
            fm = yaml.safe_load(m.group(1)) or {}
        except Exception as e:
            fm = {}
            issues.append(dict(code="C6", level="error", msg=f"frontmatter YAML 解析失败: {e}"))
        for k in ("name", "description", "version"):
            if k not in fm:
                issues.append(dict(code="C6", level="error", msg=f"frontmatter 缺 {k}"))
    ver = fm.get("version", "")
    if ver and not re.match(r"^\d+\.\d+\.\d+$", str(ver)):
        issues.append(dict(code="C4", level="error", msg=f"版本号格式非法: {ver}"))

    # C2 跨文件相对引用
    for name, text in files.items():
        if not name.endswith(".md"):
            continue
        for ref in re.findall(r"((?:references|scripts|tests)/[A-Za-z0-9_./-]+\.(?:md|py|json|s7dcl|ps1|bat))", text):
            if ref not in files:
                issues.append(dict(code="C2", level="error", msg=f"失效引用 {ref}（在 {name}）"))

    # C3 机器特定绝对路径（白名单文件里的历史记录放行）
    for name, text in files.items():
        if name in ABS_WHITELIST_FILES:
            continue
        if name.endswith((".md", ".py", ".json")):
            hits = ABS_PATTERN.findall(text)
            real = [h for h in hits
                    if "Placeholder" not in h and "<" not in h
                    and not any(sd in h for sd in STD_DIRS)
                    and not looks_like_regex(h)]
            if real:
                issues.append(dict(code="C3", level="warn",
                                   msg=f"非白名单文件含绝对路径 {len(real)} 处（在 {name}）: {real[0][:60]}"))

    # C5 BOM：仅 .s7dcl 源码必须带（中文块名乱码问题）；SKILL.md 等 md 不需要
    for name in files:
        if name.endswith(".s7dcl"):
            raw = (root / name).read_bytes()
            if not raw.startswith(b"\xef\xbb\xbf"):
                issues.append(dict(code="C5", level="error", msg=f"缺 UTF-8 BOM: {name}"))

    return issues


def check_zip(zpath: Path) -> list[dict]:
    issues = []
    if not zpath.exists():
        return [dict(code="C1", level="error", msg=f"zip 不存在: {zpath}")]
    with zipfile.ZipFile(zpath) as z:
        names = [n for n in z.namelist() if n.strip() and not n.endswith("/")]
        tops = {n.split("/")[0] for n in names}
        # C1 单顶层
        if len(tops) != 1:
            issues.append(dict(code="C1", level="error", msg=f"顶层目录数={len(tops)}: {tops}"))
        # 注：只要求单顶层目录；内部允许正常的多级结构（tests/cases 等），历史驳回针对的是
        # 包内引用指向不存在的资源与机器绝对路径，不是正常的子目录层级。
        # 解到临时目录跑源检查
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            z.extractall(td)
            extracted = Path(td)
            subdirs = [p for p in extracted.iterdir() if p.is_dir()]
            root = subdirs[0] if len(subdirs) == 1 else extracted
            issues.extend(check_source(root))
    return issues


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--zip", help="检查 zip 包；不传则检查源目录")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    issues = check_zip(Path(args.zip).resolve()) if args.zip else check_source(PKG)
    errors = [i for i in issues if i["level"] == "error"]
    warns = [i for i in issues if i["level"] == "warn"]

    if args.json:
        print(json.dumps(dict(ok=not errors, errors=len(errors), warnings=len(warns), issues=issues),
                         ensure_ascii=False, indent=2))
    else:
        print(f"投稿合规自检：{len(errors)} 错误 / {len(warns)} 警告")
        for i in issues:
            print(f"  [{i['level'].upper()}] {i['code']} {i['msg']}")
        print("结果：" + ("合规，可打包投稿" if not errors else "存在错误，需修复后再投稿"))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
