# -*- coding: utf-8 -*-
"""任务看板 + 缺漏审计。

用法（默认根目录 = 本包 bridge/，可用 TIA_BRIDGE_DIR 覆盖）：
    python task.py list                     # 看待办/进行中/阻塞
    python task.py list --status all        # 全部
    python task.py add "标题" --area sim --prio 2 [--note ...] [--evidence 路径]
    python task.py start T012
    python task.py done  T012 [--note "怎么做的"]
    python task.py block T013 --note "等什么"
    python task.py note  T012 "补一句"
    python task.py audit                    # 缺漏审计（有缺失时退出码 1）
    python task.py board                    # 生成 交付/tasks/任务看板.md
"""
from __future__ import annotations

import argparse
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


import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path

# 中文 Windows 的控制台是 GBK，✓/✗ 这类字符直接 print 会抛
# UnicodeEncodeError: 'gbk' codec can't encode —— 而崩溃的退出码 1 又与
# "有缺漏才退 1" 撞车，看起来像"审计发现问题"。这里把不可编码字符降级成 ?，
# 不动控制台编码。2026-11-30 实测复现。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")   # type: ignore[attr-defined]
    except Exception:                            # noqa: BLE001
        pass

_HERE = Path(__file__).resolve().parent
for _p in (_HERE, _HERE.parent, _HERE.parent.parent):
    if (_p / "tia_paths.py").is_file():
        sys.path.insert(0, str(_p))
        break
else:
    sys.path.insert(0, str(_HERE))
from tia_paths import bridge_root  # noqa: E402

# 默认根目录 = <bridge>（含 tools/ 与 work/ 的那层），不靠 __file__ 数层数：
# 平铺进技能包 scripts/ 后 parents[3] 会落到 .dsh\skills，看板与维度全读不到。
ROOT = Path(_env("TIA_BRIDGE_DIR") or bridge_root())  # <包>/bridge
DB = ROOT / "tools" / "tasks" / "tasks.json"
DIM = ROOT / "tools" / "tasks" / "dimensions.json"
BOARD = ROOT / "交付" / "tasks" / "任务看板.md"
SKILL = Path(os.environ.get("TIA_SKILL_MD") or "")
if not SKILL.is_file():
    # 优先本工作区的技能（bridge/.dsh/skills/tia-plc），其次本包内技能包，最后历史 ~/.dsh 副本
    for _cand in (ROOT / ".dsh" / "skills" / "tia-plc" / "SKILL.md",
                  ROOT.parent / "tia-portal-assistant" / "SKILL.md",
                  Path.home() / ".dsh" / "skills" / "tia-plc" / "SKILL.md"):
        if _cand.is_file():
            SKILL = _cand
            break
    else:
        SKILL = ROOT.parent / "tia-portal-assistant" / "SKILL.md"
ARCHIVE_WORDS = ("归档", "存档", "历史", "已删", "上一代", "示例路径")

AREAS = {
    "docsearch": "TIA 帮助检索",
    "lad": "梯形图渲染/检查",
    "net": "网络与 IP",
    "sim": "设备模型与回归",
    "openness": "Openness/MCP 自动化",
    "skill": "技能与知识沉淀",
    "doc": "交付文档",
    "misc": "其它",
}
STATUS = ("todo", "doing", "blocked", "done")
STATUS_CN = {"todo": "待办", "doing": "进行中", "blocked": "阻塞", "done": "已完成"}


# ---------------------------------------------------------------- 存储

def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def load() -> dict:
    if DB.exists():
        return json.loads(DB.read_text(encoding="utf-8"))
    return {"version": 1, "seq": 0, "tasks": []}


def save(db: dict) -> None:
    DB.parent.mkdir(parents=True, exist_ok=True)
    DB.write_text(json.dumps(db, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def find(db: dict, tid: str) -> dict:
    for t in db["tasks"]:
        if t["id"].lower() == tid.lower():
            return t
    raise SystemExit(f"没有这个任务: {tid}")


# ---------------------------------------------------------------- 命令

def cmd_add(db: dict, a) -> None:
    # 号必须取 max(计数器, 现有最大号)+1 —— 只靠计数器会因为手工改号/迁移而撞号
    # （2026-11-17 就撞过两次，done T026 打到了历史任务上）
    mx = 0
    for t in db["tasks"]:
        try:
            mx = max(mx, int(str(t["id"]).lstrip("Tt")))
        except Exception:
            pass
    db["seq"] = max(db.get("seq", 0), mx) + 1
    tid = "T%03d" % db["seq"]
    task = {
        "id": tid,
        "title": a.title,
        "area": a.area if a.area in AREAS else "misc",
        "status": a.status,
        "priority": a.prio,
        "created": now(),
        "updated": now(),
        "source": a.source,
        "notes": [a.note] if a.note else [],
        "evidence": a.evidence or [],
    }
    db["tasks"].append(task)
    save(db)
    print(f"+ {tid} [{STATUS_CN[a.status]}] {a.title}")


def _prio(v):
    """兼容历史数据里 priority 写成 high/normal 的情况。"""
    if isinstance(v, str):
        return {"urgent": 0, "high": 1, "normal": 2, "low": 3}.get(v.strip().lower(), 2)
    return v if isinstance(v, int) else 2


def cmd_list(db: dict, a) -> None:
    want = STATUS if a.status == "all" else (a.status,) if a.status != "open" else ("todo", "doing", "blocked")
    rows = [t for t in db["tasks"] if t["status"] in want and (not a.area or t["area"] == a.area)]
    if not rows:
        print("（空）")
        return
    order = {s: i for i, s in enumerate(STATUS)}
    rows.sort(key=lambda t: (order[t["status"]], _prio(t["priority"]), t["id"]))
    cur = None
    for t in rows:
        if t["status"] != cur:
            cur = t["status"]
            print(f"\n== {STATUS_CN[cur]} ==")
        mark = "!!! " if t["priority"] == 1 else ""
        print(f"  {t['id']} {mark}{t['title']}  ({AREAS.get(t['area'], t['area'])})")
        for n in t["notes"][-2:]:
            print(f"       · {n}")
    print(f"\n合计 {len(rows)} 条")


def _set(db: dict, tid: str, status: str | None = None, note: str | None = None) -> None:
    t = find(db, tid)
    if status:
        t["status"] = status
    if note:
        t["notes"].append(f"[{now()}] {note}")
    t["updated"] = now()
    save(db)
    print(f"~ {t['id']} {STATUS_CN[t['status']]} {t['title']}")


def cmd_board(db: dict, a) -> None:
    lines = ["# 任务看板", "", f"> 更新：{now()}", ""]
    for st in ("doing", "blocked", "todo"):
        rows = [t for t in db["tasks"] if t["status"] == st]
        if not rows:
            continue
        rows.sort(key=lambda t: (_prio(t.get("priority")), t["id"]))
        lines.append(f"## {STATUS_CN[st]}（{len(rows)}）")
        lines.append("")
        for t in rows:
            lines.append(f"- [ ] **{t['id']}** {t['title']} — *{AREAS.get(t['area'], t['area'])}*")
            for n in t["notes"]:
                lines.append(f"  - {n}")
        lines.append("")
    done = [t for t in db["tasks"] if t["status"] == "done"]
    lines.append(f"## 已完成（{len(done)}）")
    lines.append("")
    for t in sorted(done, key=lambda x: x["id"]):
        lines.append(f"- [x] **{t['id']}** {t['title']} — *{AREAS.get(t['area'], t['area'])}*")
    lines.append("")
    BOARD.parent.mkdir(parents=True, exist_ok=True)
    BOARD.write_text("\n".join(lines), encoding="utf-8")
    print(f"看板已写 {BOARD}（待办 {sum(1 for t in db['tasks'] if t['status']=='todo')} / "
          f"已完成 {len(done)}）")


# ---------------------------------------------------------------- 审计

def _rel(p: str | Path) -> Path:
    s = str(p)
    if s.startswith("<SKILL_DIR>"):
        return SKILL.parent / s[len("<SKILL_DIR>"):].lstrip("/\\")
    p = Path(s)
    return p if p.is_absolute() else ROOT / p


def check_dim(d: dict) -> tuple[bool, str]:
    c = d.get("check", {})
    kind = c.get("kind", "file")
    if kind == "file":
        ok = _rel(c["path"]).exists()
        return ok, c["path"]
    if kind == "dir_has_files":
        p = _rel(c["path"])
        n = len(list(p.glob(c.get("glob", "*")))) if p.is_dir() else 0
        return n > 0, f"{c['path']} ({n} 个文件)"
    if kind == "file_contains":
        p = _rel(c["path"])
        if not p.exists():
            return False, f"{c['path']} 不存在"
        s = p.read_text(encoding="utf-8", errors="replace")
        ok = c["text"] in s
        return ok, f"{c['path']} 含 “{c['text'][:40]}”"
    if kind == "grep":
        p = _rel(c["path"])
        if not p.exists():
            return False, f"{c['path']} 不存在"
        s = p.read_text(encoding="utf-8", errors="replace")
        n = len(re.findall(c["pattern"], s))
        return n >= c.get("min", 1), f"{c['path']} 命中 {n} 次 /{c['pattern']}/"
    return False, f"未知 check kind: {kind}"


def rule_r1_blocks_without_tests() -> list[str]:
    """src 里的 FB，看测试台有没有提到它对应的实例 DB。"""
    src = ROOT / "work" / "motion_sim" / "src"
    rt = ROOT / "work" / "motion_sim" / "tools" / "run_tests.py"
    if not src.is_dir() or not rt.exists():
        return []
    s = rt.read_text(encoding="utf-8", errors="replace")
    out = []
    for f in sorted(src.glob("*.scl")):
        m = re.search(r'FUNCTION_BLOCK\s+"?(FB_\w+)"?', f.read_text(encoding="utf-8-sig", errors="replace"))
        if not m:
            continue
        name = m.group(1)
        db = ("DB_Cluster" if re.search(r"Servo|Plant|Encoder", name)
              else "DB_Drive" if re.search(r"VFD|Stepper", name)
              else "DB_Axis" if "Axis" in name else None)
        if db and db not in s:
            out.append(f"{name} → 测试台里没有 {db} 的用例")
    return out


def rule_r2_baseline() -> list[str]:
    if not (ROOT / "work" / "motion_sim" / "tools").is_dir():
        return []                    # 包内不含回归工具链，这条规则不适用
    p = ROOT / "work" / "motion_sim" / "tools" / "last_run.json"
    if not p.exists():
        return ["没有回归基线 last_run.json（跑一次 run_tests.py 会生成，用来对比“上次是不是掉了”）"]
    b = json.loads(p.read_text(encoding="utf-8"))
    if b.get("passed") != b.get("total"):
        return [f"上次回归未全绿：{b.get('passed')}/{b.get('total')}（{b.get('when')}）"]
    return []


def rule_r3_stale_docs() -> list[str]:
    src = ROOT / "work" / "motion_sim" / "src"
    docs = ROOT / "交付" / "motion_sim"
    if not src.is_dir() or not docs.is_dir():
        return []
    newest_src = max((f.stat().st_mtime for f in src.glob("*.scl")), default=0)
    out = []
    for f in docs.glob("*.md"):
        if f.stat().st_mtime < newest_src:
            dt = (newest_src - f.stat().st_mtime) / 3600
            out.append(f"{f.name} 比源码旧 {dt:.1f} 小时，可能没跟上改动")
    return out


def rule_r4_markers() -> list[str]:
    out = []
    pat = re.compile(r"(TODO|FIXME|待办|暂不支持|临时绕过)")
    for base, exts in ((ROOT / "work" / "motion_sim" / "src", (".scl",)),
                       (ROOT / "tools", (".py",))):
        if not base.is_dir():
            continue
        for f in base.rglob("*"):
            if f.suffix not in exts or not f.is_file() or "tasks" in f.parts:
                continue
            for i, line in enumerate(f.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if "re.compile" in line or "pat.search" in line:
                    continue
                if pat.search(line):
                    out.append(f"{f.relative_to(ROOT)}:{i}: {line.strip()[:80]}")
    return out


def rule_r5_skill_paths() -> list[str]:
    """技能里写死的工作区绝对路径，实际还在不在。

    跳过：模板路径（含 < > * ?）、以及出现在"归档/存档/历史/已删/上一代"
    这些句子里（或这些标题的整节）的路径——那些是历史叙述，不是活路径。
    """
    if not SKILL.exists():
        return ["技能文件不存在"]
    s = SKILL.read_text(encoding="utf-8", errors="replace")
    out = []
    archived = False
    for line in s.splitlines():
        st = line.strip()
        if st.startswith("#") or st.startswith("| "):
            archived = any(w in line for w in ARCHIVE_WORDS)
        elif not st:
            continue
        if archived or any(w in line for w in ARCHIVE_WORDS):
            continue
        for m in set(re.findall(r"D:\\DeepSeek\\[^\s`\"'）)]+", line)):
            p = Path(m.replace("\\\\", "\\"))
            if any(ch in m for ch in ("*", "?", "<", ">")):
                continue
            if not p.exists():
                out.append(f"技能引用的路径不存在: {m}")
    return out


RULES = [
    ("R1 设备块无用例", rule_r1_blocks_without_tests),
    ("R2 回归基线", rule_r2_baseline),
    ("R3 交付文档新鲜度", rule_r3_stale_docs),
    ("R4 代码里的 TODO", rule_r4_markers),
    ("R5 技能引用路径", rule_r5_skill_paths),
]


def cmd_audit(db: dict, a) -> None:
    print(f"== 缺漏审计 {now()} ==")
    open_tasks = [t for t in db["tasks"] if t["status"] in ("todo", "doing", "blocked")]
    print(f"\n[任务] 未完成 {len(open_tasks)} 条"
          f"（待办 {sum(1 for t in open_tasks if t['status']=='todo')} / "
          f"进行中 {sum(1 for t in open_tasks if t['status']=='doing')} / "
          f"阻塞 {sum(1 for t in open_tasks if t['status']=='blocked')}）")
    for t in sorted(open_tasks, key=lambda x: _prio(x["priority"])):
        print(f"  {t['id']} [{STATUS_CN[t['status']]}] {t['title']}")

    missing = 0
    if DIM.exists():
        dims = json.loads(DIM.read_text(encoding="utf-8"))
        print(f"\n[覆盖维度] {len(dims)} 项")
        allow = {x.strip() for x in (getattr(a, "allow_missing", "") or "").split(",") if x.strip()}
        skipped = 0
        for d in dims:
            ok, detail = check_dim(d)
            if not ok and d["id"] in allow:
                skipped += 1
                print(f"  ~ {d['id']:<22} {d['desc']}  （按声明跳过：可再生件未重建）")
                continue
            if not ok:
                missing += 1
                print(f"  ✗ {d['id']:<22} {d['desc']}  ({detail})")
        print(f"  → 通过 {len(dims)-missing-skipped} / 缺失 {missing}"
              + (f" / 声明跳过 {skipped}" if skipped else ""))

    rule_hits = 0
    print("\n[规则]")
    for name, fn in RULES:
        try:
            hits = fn()
        except Exception as e:  # 规则自己坏了不要拖垮审计
            hits = [f"规则执行失败: {e}"]
        if hits:
            rule_hits += len(hits)
            print(f"  ✗ {name}: {len(hits)} 处")
            for h in hits[:6]:
                print(f"     - {h}")
            if len(hits) > 6:
                print(f"     … 还有 {len(hits)-6} 处")
        else:
            print(f"  ✓ {name}")

    bad = missing + rule_hits
    print(f"\n结论：{'干净' if bad == 0 else str(bad) + ' 处缺漏待处理'}")
    if a.strict and bad:
        sys.exit(1)


def cmd_sync(db: dict, a) -> None:
    """把审计发现的缺漏自动登记成待办（不重复登记）。"""
    added = 0
    known = {t["title"] for t in db["tasks"]}
    items: list[tuple[str, str, int]] = []
    for h in rule_r2_baseline():
        items.append((h, "sim", 2))
    for h in rule_r1_blocks_without_tests():
        items.append((h, "sim", 2))
    for h in rule_r3_stale_docs():
        items.append((h, "doc", 3))
    if DIM.exists():
        for d in json.loads(DIM.read_text(encoding="utf-8")):
            ok, _ = check_dim(d)
            if not ok:
                items.append((f"补上：{d['desc']}", d.get("area", "misc"), d.get("priority", 3)))
    for title, area, prio in items:
        if title in known:
            continue
        # 与 cmd_add 一致：先取现有最大号再 +1，避免 seq 落后时撞号（2026-11-17 撞过两次）
        nums = [int(m.group(1)) for t in db["tasks"]
                if (m := re.match(r"T(\d+)$", str(t.get("id", ""))))]
        db["seq"] = max([db.get("seq", 0), *nums]) + 1
        db["tasks"].append({
            "id": "T%03d" % db["seq"], "title": title, "area": area, "status": "todo",
            "priority": prio, "created": now(), "updated": now(), "source": "audit",
            "notes": ["审计自动登记"], "evidence": [],
        })
        added += 1
    save(db)
    print(f"审计同步：新增 {added} 条待办")


# ---------------------------------------------------------------- 入口

def main() -> None:
    ap = argparse.ArgumentParser(description="任务看板 + 缺漏审计")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("list"); p.add_argument("--status", default="open")
    p.add_argument("--area")
    p = sub.add_parser("add"); p.add_argument("title")
    p.add_argument("--area", default="misc"); p.add_argument("--prio", type=int, default=2)
    p.add_argument("--status", default="todo", choices=STATUS)
    p.add_argument("--note"); p.add_argument("--evidence", action="append")
    p.add_argument("--source", default="user")
    p = sub.add_parser("start"); p.add_argument("id")
    p = sub.add_parser("done"); p.add_argument("id"); p.add_argument("--note")
    p = sub.add_parser("block"); p.add_argument("id"); p.add_argument("--note")
    p = sub.add_parser("note"); p.add_argument("id"); p.add_argument("text")
    p = sub.add_parser("board")
    p = sub.add_parser("audit"); p.add_argument("--strict", action="store_true")
    p.add_argument("--allow-missing", default="",
                   help="逗号分隔维度 id；这些是可再生件（如帮助索引），缺了只提示不算缺漏")
    sub.add_parser("sync")

    a = ap.parse_args()
    db = load()
    if a.cmd == "add":
        cmd_add(db, a)
    elif a.cmd == "list":
        cmd_list(db, a)
    elif a.cmd == "start":
        _set(db, a.id, "doing")
    elif a.cmd == "done":
        _set(db, a.id, "done", a.note)
    elif a.cmd == "block":
        _set(db, a.id, "blocked", a.note or "阻塞")
    elif a.cmd == "note":
        _set(db, a.id, None, a.text)
    elif a.cmd == "board":
        cmd_board(db, a)
    elif a.cmd == "audit":
        cmd_audit(db, a)
    elif a.cmd == "sync":
        cmd_sync(db, a)
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
