#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""算法级防幻觉验证门禁（借鉴 SemaPLC Algorithm 1，v4.1 ACL 安全版）。

核心铁律：
  1. 任何目标源码文件（.scl / .s7dcl / .s7res / .json）哈希一旦变化，
     之前所有已通过的验证标记（lint / sim / compile / export_verify）立即自动作废！
  2. 每个检查阶段限制自修重试预算（默认 max_retries=2），防止无限盲改；
  3. 只有当前文件指纹下所有必选阶段都拿到机器回执（passed），`check-deliverable` 才返回 0。

用法：
  python verify_gate.py init --target <文件或目录> [--state .verify_gate.json]
  python verify_gate.py record --stage lint|sim|compile|export_verify --passed|--failed [--note "..."]
  python verify_gate.py status [--state .verify_gate.json] [--json]
  python verify_gate.py check-deliverable [--require lint sim compile export_verify]
  python verify_gate.py export-check <导出目录>   # 导出完整性校验，通过则自动记 export_verify
  python verify_gate.py stage-table               # 每个阶段谁来产证
  python verify_gate.py --self-test

阶段与生产者（以前 export_verify 没人产证，check-deliverable 永远 MISSING）：
  lint           ← scl_lint.py / lad_lint.py / s7dcl_lint.py（本机静态检查，退出码 0）
  sim            ← 仿真/场景回放（plc.py sim 或 motion_sim 的 run_tests.py）
  compile        ← CompileSoftware / compile_diag.py（编译 0 error 的机器回执）
  export_verify  ← 本文件 `export-check`：导出件齐全、编码正确、过导入前闸
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SOURCE_EXTS = {".scl", ".s7dcl", ".s7res", ".xml", ".json"}
DEFAULT_REQUIRED = ("lint", "sim", "compile", "export_verify")


def _utf8() -> None:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


@contextmanager
def _tempdir(prefix: str = "tia-vg-") -> Iterator[Path]:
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


def compute_tree_fingerprint(target: Path, exclude: Path | None = None) -> tuple[str, dict[str, str]]:
    files: dict[str, str] = {}
    ex_res = exclude.resolve() if exclude else None
    if target.is_file():
        files[target.name] = hashlib.sha256(target.read_bytes()).hexdigest()[:16]
    elif target.is_dir():
        for p in sorted(target.rglob("*")):
            if not p.is_file() or ".git" in p.parts:
                continue
            if p.name.startswith(".") and p.suffix.lower() == ".json":
                continue
            if ex_res is not None and p.resolve() == ex_res:
                continue
            if p.suffix.lower() in SOURCE_EXTS:
                rel = p.relative_to(target).as_posix()
                files[rel] = hashlib.sha256(p.read_bytes()).hexdigest()[:16]
    h = hashlib.sha256(json.dumps(files, sort_keys=True).encode("utf-8")).hexdigest()[:16]
    return h, files


def _load(state_path: Path) -> dict:
    if not state_path.exists():
        raise SystemExit(f"门禁状态文件不存在：{state_path}（请先运行 verify_gate.py init --target <路径>）")
    return json.loads(state_path.read_text(encoding="utf-8"))


def _save(state_path: Path, data: dict) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _invalidate_if_drifted(data: dict, state_path: Path | None = None) -> bool:
    target = Path(data["target"])
    cur_fp, cur_files = compute_tree_fingerprint(target, exclude=state_path)
    if cur_fp != data.get("fingerprint"):
        data["invalidated_history"].append({
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "old_fp": data.get("fingerprint"),
            "new_fp": cur_fp,
            "reason": "源码已修改，旧验证结论自动作废",
        })
        data["fingerprint"] = cur_fp
        data["files"] = cur_files
        data["stages"] = {}
        return True
    return False


def cmd_init(target: Path, state_path: Path, max_retries: int = 2) -> int:
    target = target.resolve()
    if not target.exists():
        print(f"目标不存在：{target}")
        return 1
    fp, files = compute_tree_fingerprint(target, exclude=state_path)
    data = {
        "target": str(target),
        "fingerprint": fp,
        "files": files,
        "max_retries": max_retries,
        "stages": {},
        "attempts": {},
        "invalidated_history": [],
    }
    _save(state_path, data)
    print(f"[INIT] 已锁定 {len(files)} 个文件（指纹 {fp}）→ {state_path}")
    return 0


def cmd_record(state_path: Path, stage: str, passed: bool, note: str = "") -> int:
    data = _load(state_path)
    drifted = _invalidate_if_drifted(data, state_path)
    if drifted:
        print(f"[INVALIDATED] 检测到源码变更，已清空旧绿灯并切换到新指纹 {data['fingerprint']}")
    attempts = data["attempts"].get(stage, 0) + 1
    data["attempts"][stage] = attempts
    data["stages"][stage] = {
        "passed": passed,
        "fingerprint": data["fingerprint"],
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "attempt": attempts,
        "note": note,
    }
    _save(state_path, data)
    max_r = int(data.get("max_retries", 2))
    budget_msg = ""
    if not passed and attempts > max_r:
        budget_msg = f"（已超出自修预算 {max_r} 次，应停下向人工汇报而非继续盲改）"
    print(f"[RECORD] {stage} = {'PASS' if passed else 'FAIL'} @ fp={data['fingerprint']} 第{attempts}次 {budget_msg}")
    return 0 if passed else 1


def _find_s7dcl_lint():
    """把 s7dcl_lint 找出来（它和本文件不在同一目录：lad/ 与 scl/）。"""
    import sys as _sys
    here = Path(__file__).resolve().parent
    cands = [here, here.parent, here.parent / "lad", here.parent / "scripts",
             here / "lad", Path.cwd()]
    try:
        import s7dcl_lint  # noqa: F401
        return _sys.modules["s7dcl_lint"]
    except Exception:
        pass
    for c in cands:
        if (c / "s7dcl_lint.py").is_file():
            _sys.path.insert(0, str(c))
            try:
                import s7dcl_lint  # noqa: F811
                return _sys.modules["s7dcl_lint"]
            except Exception:
                continue
    return None


def export_problems(export_dir: Path) -> tuple[list[str], list[str], int]:
    """检查一批导出件能不能拿去导入。返回 (errors, warns, 检查的文件数)。"""
    errors: list[str] = []
    warns: list[str] = []
    if not export_dir.is_dir():
        return [f"不是目录：{export_dir}"], warns, 0
    files = [p for p in export_dir.rglob("*") if p.is_file()
             and p.suffix.lower() in (".s7dcl", ".s7res", ".scl")]
    if not files:
        return [f"目录里没有 .s7dcl/.s7res/.scl：{export_dir}"], warns, 0

    for p in files:
        raw = p.read_bytes()
        bom = raw.startswith(b"\xef\xbb\xbf")
        double = raw.startswith(b"\xef\xbb\xbf\xef\xbb\xbf")
        suffix = p.suffix.lower()
        if double:
            errors.append(f"{p.name}: 双 BOM（efbbbfefbbbf），导入必 Failure")
            continue
        if suffix in (".s7dcl", ".s7res"):
            if not bom:
                errors.append(f"{p.name}: 缺 UTF-8 BOM（TIA 会按 GBK 读，中文变乱码）")
        else:  # .scl：纯 ASCII 可以不带 BOM，出现中文就必须带
            body = raw[len(b"\xef\xbb\xbf"):] if bom else raw
            try:
                body.decode("ascii")
            except UnicodeDecodeError:
                if not bom:
                    errors.append(f"{p.name}: 含非 ASCII 但缺 UTF-8 BOM")

    dcl = [p for p in files if p.suffix.lower() == ".s7dcl"]
    for p in dcl:
        if not p.with_suffix(".s7res").is_file():
            warns.append(f"{p.name}: 缺同名 .s7res（块注释导入需要，缺了可能 Failure）")

    mod = _find_s7dcl_lint()
    if mod is None:
        warns.append("没找到 s7dcl_lint.py，跳过导入前闸（编码检查仍然做了）")
    else:
        for p in dcl:
            try:
                text = p.read_text(encoding="utf-8-sig")
            except OSError as e:
                errors.append(f"{p.name}: 读不了（{e}）")
                continue
            for it in mod.lint(p, text):
                if it.level == "error":
                    errors.append(f"{p.name}:{it.line} {it.code} {it.msg}")
    return errors, warns, len(files)


def cmd_export_check(export_dir: Path, state_path: Path, as_json: bool = False) -> int:
    errors, warns, n = export_problems(export_dir)
    ok = not errors
    if as_json:
        print(json.dumps(dict(ok=ok, files=n, errors=errors, warns=warns),
                         ensure_ascii=False, indent=2))
    else:
        print(f"[EXPORT] {export_dir}：{n} 个文件，error {len(errors)} / warn {len(warns)}")
        for e in errors[:40]:
            print("  !! " + e)
        if len(errors) > 40:
            print(f"  ... 还有 {len(errors) - 40} 条")
        for w in warns[:20]:
            print("  ?  " + w)
        print("结论：" + ("导出件可导入" if ok else "导出件有问题，先修再导入"))
    note = f"{n} 个文件，error {len(errors)} / warn {len(warns)}"
    cmd_record(state_path, "export_verify", ok, note)
    return 0 if ok else 1


def cmd_check(state_path: Path, required: list[str], as_json: bool = False) -> int:
    data = _load(state_path)
    drifted = _invalidate_if_drifted(data, state_path)
    if drifted:
        _save(state_path, data)
    stages = data.get("stages", {})
    missing, failed = [], []
    for req in required:
        rec = stages.get(req)
        if not rec or rec.get("fingerprint") != data["fingerprint"]:
            missing.append(req)
        elif not rec.get("passed"):
            failed.append(req)
    ok = (not drifted) and (not missing) and (not failed)
    report = {
        "deliverable_ok": ok,
        "drifted_and_invalidated": drifted,
        "fingerprint": data["fingerprint"],
        "required": required,
        "missing": missing,
        "failed": failed,
        "stages": stages,
    }
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"指纹：{data['fingerprint']} | 源码是否漂移作废：{'是' if drifted else '否'}")
        for req in required:
            rec = stages.get(req)
            st = "PASS" if (rec and rec.get("passed")) else ("FAIL" if rec else "MISSING")
            print(f"  - {req:15s}: {st}")
        print("结论：" + ("允许交付（全部证据齐备且未漂移）" if ok else "禁止宣称交付完成（存在缺失/失败/已作废项）"))
    return 0 if ok else 1


def stage_table() -> int:
    rows = [
        ("lint", "scl_lint.py / lad_lint.py / s7dcl_lint.py", "静态检查退出码 0"),
        ("sim", "plc.py sim 或 motion_sim/tools/run_tests.py", "场景回放全过"),
        ("compile", "CompileSoftware / compile_diag.py", "编译 0 error 的机器回执"),
        ("export_verify", "verify_gate.py export-check <目录>", "导出件齐全、编码对、过导入前闸"),
    ]
    def w(t):  # 中文按两个字符宽算，否则表歪
        return sum(2 if ord(ch) > 0x2E80 else 1 for ch in t)

    def pad(t, n):
        return t + " " * max(0, n - w(t))

    print(pad("阶段", 16) + pad("生产者", 48) + "判据")
    for a, b, c in rows:
        print(pad(a, 16) + pad(b, 48) + c)
    print("\n提示：四个阶段都必须是**当前指纹下**的回执；改一个字节就全部作废。")
    return 0


def self_test() -> int:
    with _tempdir("tia-vg-") as root:
        src = root / "FB_Test.scl"
        state = root / ".gate.json"
        src.write_text("FUNCTION_BLOCK FB_Test\nBEGIN\nEND_FUNCTION_BLOCK\n", encoding="utf-8")
        assert cmd_init(root, state) == 0
        assert cmd_record(state, "lint", True) == 0
        assert cmd_record(state, "sim", True) == 0
        assert cmd_check(state, ["lint", "sim"]) == 0
        src.write_text("FUNCTION_BLOCK FB_Test\n// edited\nBEGIN\nEND_FUNCTION_BLOCK\n", encoding="utf-8")
        assert cmd_check(state, ["lint", "sim"]) == 1
        print("[self-test] verify_gate 改动即作废机制 -> OK")
    return 0


def main() -> int:
    _utf8()
    ap = argparse.ArgumentParser(description="SemaPLC 式算法级防幻觉验证门禁")
    ap.add_argument("--self-test", action="store_true")
    sub = ap.add_subparsers(dest="cmd")

    p_init = sub.add_parser("init")
    p_init.add_argument("--target", required=True)
    p_init.add_argument("--state", default=".verify_gate.json")
    p_init.add_argument("--max-retries", type=int, default=2)

    p_rec = sub.add_parser("record")
    p_rec.add_argument("--stage", required=True)
    g = p_rec.add_mutually_exclusive_group(required=True)
    g.add_argument("--passed", action="store_true")
    g.add_argument("--failed", action="store_true")
    p_rec.add_argument("--note", default="")
    p_rec.add_argument("--state", default=".verify_gate.json")

    p_chk = sub.add_parser("check-deliverable")
    p_chk.add_argument("--require", nargs="+", default=list(DEFAULT_REQUIRED))
    p_chk.add_argument("--state", default=".verify_gate.json")
    p_chk.add_argument("--json", action="store_true")

    p_ex = sub.add_parser("export-check")
    p_ex.add_argument("dir", help="导出目录（vci_export --sd 或 ExportAsDocuments 的产物）")
    p_ex.add_argument("--state", default=".verify_gate.json")
    p_ex.add_argument("--json", action="store_true")

    sub.add_parser("stage-table")

    p_st = sub.add_parser("status")
    p_st.add_argument("--state", default=".verify_gate.json")
    p_st.add_argument("--json", action="store_true")

    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if a.cmd == "init":
        return cmd_init(Path(a.target), Path(a.state), a.max_retries)
    if a.cmd == "record":
        return cmd_record(Path(a.state), a.stage, a.passed, a.note)
    if a.cmd == "export-check":
        return cmd_export_check(Path(a.dir), Path(a.state), a.json)
    if a.cmd == "stage-table":
        return stage_table()
    if a.cmd in ("check-deliverable", "status"):
        req = getattr(a, "require", list(DEFAULT_REQUIRED))
        return cmd_check(Path(a.state), req, a.json)
    ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
