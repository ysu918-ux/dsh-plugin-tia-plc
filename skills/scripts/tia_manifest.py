#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""项目级导出格式清单 `tia.json` 管理工具（借鉴 heilingbrunner/tiaportal-mcp，v4.1 ACL 安全版）。

用途：把团队/项目使用的导出格式写死在仓库根目录的 `tia.json` 里，
防止不同工程师本地 TIA 设置不同造成 Git 无效 diff（例如有人导 SimaticSD、有人导 SimaticML）。

用法：
  python tia_manifest.py init [--tia 21] [--out tia.json]
  python tia_manifest.py check [--manifest tia.json] [--vci-dir <导出目录>]
  python tia_manifest.py --self-test
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

DEFAULT_V21 = {
    "schemaVersion": "1.0",
    "tiaMajorVersion": 21,
    "encoding": {
        "s7dcl": "utf-8-sig",
        "s7res": "utf-8-sig",
        "scl": "utf-8",
        "xml": "utf-8-sig",
    },
    "exportFormats": {
        "SCL": "SimaticSD",
        "LAD": "SimaticSD",
        "DB": "SimaticSD",
        "UDT": "SimaticSD",
        "TagTable": "SimaticML",
        "HMI": "SimaticML",
    },
    "writeGuard": {
        "requireExplicitSave": True,
        "requireExportVerificationAfterImport": True,
    },
}

DEFAULT_V20 = {
    **DEFAULT_V21,
    "tiaMajorVersion": 20,
    "exportFormats": {
        **DEFAULT_V21["exportFormats"],
        "UDT": "SimaticML",
    },
}


def _utf8() -> None:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


@contextmanager
def _tempdir(prefix: str = "tia-mf-") -> Iterator[Path]:
    """普通目录 + 尽力清理（避免受限 ACL 下 TemporaryDirectory/mkdtemp(0700) 假红）。"""
    base = Path(tempfile.gettempdir())
    cand = base / f"{prefix}{uuid.uuid4().hex[:8]}"
    try:
        cand.mkdir(parents=True, exist_ok=False)
    except OSError:
        cand = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        yield cand
    finally:
        shutil.rmtree(cand, ignore_errors=True)


def init_manifest(out_path: Path, tia_ver: int = 21) -> int:
    tpl = DEFAULT_V21 if tia_ver >= 21 else DEFAULT_V20
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(tpl, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[OK] 已生成 tia.json (TIA V{tia_ver}) → {out_path}")
    return 0


def check_manifest(manifest_path: Path, vci_dir: Path | None = None) -> int:
    if not manifest_path.exists():
        print(f"[FAIL] 找不到 {manifest_path}")
        return 1
    data = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    problems: list[str] = []
    fmts = data.get("exportFormats") or {}
    for key in ("SCL", "LAD", "UDT", "TagTable"):
        if key not in fmts:
            problems.append(f"exportFormats 缺少 {key}")
    if vci_dir and vci_dir.is_dir():
        for p in sorted(vci_dir.rglob("*")):
            if not p.is_file() or ".git" in p.parts:
                continue
            if p.suffix.lower() in (".s7dcl", ".s7res"):
                raw = p.read_bytes()
                if not raw.startswith(b"\xef\xbb\xbf"):
                    problems.append(f"编码违规（缺 UTF-8 BOM）：{p.relative_to(vci_dir)}")
            if p.name.startswith("Type_") and fmts.get("UDT") == "SimaticSD" and p.suffix.lower() == ".xml":
                problems.append(f"格式漂移（tia.json 要求 UDT 用 SimaticSD，但导出了 XML）：{p.name}")
    if problems:
        print(f"[FAIL] 发现 {len(problems)} 项格式/编码问题：")
        for pr in problems:
            print("  - " + pr)
        return 1
    print(f"[OK] tia.json 校验通过（TIA V{data.get('tiaMajorVersion')}）")
    return 0


def self_test() -> int:
    with _tempdir("tia-mf-") as root:
        mf = root / "tia.json"
        vci = root / "vci"
        vci.mkdir()
        assert init_manifest(mf, 21) == 0
        (vci / "FB_Ok.s7dcl").write_bytes(b"\xef\xbb\xbfFUNCTION_BLOCK FB_Ok\n")
        assert check_manifest(mf, vci) == 0
        (vci / "FB_NoBom.s7dcl").write_bytes(b"FUNCTION_BLOCK FB_NoBom\n")
        assert check_manifest(mf, vci) == 1
        print("[self-test] tia_manifest BOM 与格式锁校验 -> OK")
    return 0


def main() -> int:
    _utf8()
    ap = argparse.ArgumentParser(description="项目级 tia.json 导出格式锁")
    ap.add_argument("--self-test", action="store_true")
    sub = ap.add_subparsers(dest="cmd")
    p_i = sub.add_parser("init")
    p_i.add_argument("--tia", type=int, default=21)
    p_i.add_argument("--out", default="tia.json")
    p_c = sub.add_parser("check")
    p_c.add_argument("--manifest", default="tia.json")
    p_c.add_argument("--vci-dir", default="")
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if a.cmd == "init":
        return init_manifest(Path(a.out), a.tia)
    if a.cmd == "check":
        return check_manifest(Path(a.manifest), Path(a.vci_dir) if a.vci_dir else None)
    ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
