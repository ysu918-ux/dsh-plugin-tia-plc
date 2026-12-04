#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""崩溃诊断：一次把「崩在哪 / 进程还在不在 / 系统记了什么」收成一个报告目录。

为什么需要它（西门子官方 crash-diagnosis 的要点）：
  1. Openness 走 .NET Remoting over named pipe。TIA 服务端硬崩时客户端**不会立刻收到异常**，
     只有下一次调用才抛；所以"报错的那次"几乎从来不是崩的那次 → 得看面包屑（`bc.py`）。
  2. 进程还在 ≠ 没崩：可能是服务端已崩、客户端还挂着等管道；也可能是 TIA 弹了模态框卡死。
     三种情况处置完全不同（重启 TIA / 关弹窗 / 换通信方式），所以要**分开取证**。
  3. 系统自己记了证据：Application 日志的 1000/1026、WER ReportArchive、CrashDumps。
     这些是"崩没崩"的独立旁证，比猜靠谱。

收集什么（全部只读）：
  bc   面包屑日志 → 崩溃点（最后一条没有 RETURNED 的 BEFORE）+ 末尾若干行
  proc TIA 相关进程（Siemens.Automation.*）在不在、几个
  evt  Application 日志里最近 N 分钟、级别 1-2 的事件（过滤 Siemens/TIA 关键字）
  wer  WER/ReportArchive、ReportQueue 里最近的西门子报告目录
  dmp  %LOCALAPPDATA%\\CrashDumps 里最近的 .dmp

用法：
  python tools/openness/diag.py                 # 收证据 → work/diag/diag-<时间戳>/
  python tools/openness/diag.py --bc <日志> --minutes 60 --out <目录>
  python tools/openness/diag.py --demo          # 造一份假现场，验证判定逻辑

退出码：0 = 出了报告；1 = 没崩也没日志可看（报告里会写明"证据不足"）。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from datetime import datetime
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

_HERE = Path(__file__).resolve().parent
for _p in (_HERE, _HERE.parent, _HERE.parent.parent):
    if (_p / "tia_paths.py").is_file():
        sys.path.insert(0, str(_p))
        break
else:
    sys.path.insert(0, str(_HERE))
from tia_paths import bridge_root  # noqa: E402

ROOT = Path(bridge_root())          # <bridge>：含 tools/ 与 work/ 的那层，不按层数数
DEFAULT_BC = ROOT / "work" / "openness_bc.log"
DEFAULT_OUT = ROOT / "work" / "diag"


def _ps(cmd: str, timeout: float = 20.0) -> str:
    """跑一段 PowerShell；失败返回空串——诊断工具本身绝不能崩。"""
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
                           capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace")
        return (r.stdout or "").strip()
    except Exception:                                # noqa: BLE001
        return ""


def collect_procs() -> dict:
    out = _ps("Get-Process | Where-Object { $_.ProcessName -like 'Siemens*' -or "
              "$_.ProcessName -like 'TiaPortal*' -or $_.ProcessName -like 'V-Assistant*' } | "
              "ForEach-Object { \"$($_.ProcessName)|$($_.Id)|$($_.StartTime.ToString('HH:mm:ss'))\" }")
    procs = []
    for line in out.splitlines():
        parts = line.split("|")
        if len(parts) >= 3:
            procs.append({"name": parts[0].strip(), "pid": parts[1].strip(), "started": parts[2].strip()})
    portal = [p for p in procs if "Portal" in p["name"]]
    return {"all": procs, "portal_count": len(portal), "portal_alive": bool(portal)}


def collect_events(minutes: int) -> list[dict]:
    q = (f"Get-WinEvent -FilterHashtable @{{LogName='Application'; "
         f"StartTime=(Get-Date).AddMinutes(-{int(minutes)}); Level=1,2}} -MaxEvents 40 "
         f"-ErrorAction SilentlyContinue | Where-Object {{ $_.Message -match 'Siemens|TIA|Openness' }} | "
         f"ForEach-Object {{ \"$($_.TimeCreated.ToString('HH:mm:ss'))|$($_.Id)|$($_.ProviderName)|"
         f"$($_.Message -replace \"`r?`n\",' ' ).Substring(0,[Math]::Min(160,$_.Message.Length))\" }}")
    out = _ps(q, timeout=40.0)
    evts = []
    for line in out.splitlines():
        parts = line.split("|", 3)
        if len(parts) >= 4:
            evts.append({"time": parts[0].strip(), "id": parts[1].strip(),
                         "provider": parts[2].strip(), "message": parts[3].strip()})
    return evts


def collect_wer(minutes: int) -> list[str]:
    out = _ps("$cut=(Get-Date).AddMinutes(-%d); "
              "@('C:\\ProgramData\\Microsoft\\Windows\\WER\\ReportArchive',"
              "'C:\\ProgramData\\Microsoft\\Windows\\WER\\ReportQueue') | ForEach-Object { "
              "if (Test-Path $_) { Get-ChildItem $_ -ErrorAction SilentlyContinue | "
              "Where-Object { $_.LastWriteTime -gt $cut -and $_.Name -match 'Siemens|TIA|Portal' } | "
              "ForEach-Object { \"$($_.LastWriteTime.ToString('HH:mm:ss'))|$($_.FullName)\" } } }"
              % int(minutes), timeout=30.0)
    return [l for l in out.splitlines() if "|" in l]


def collect_dumps(minutes: int) -> list[str]:
    out = _ps("$cut=(Get-Date).AddMinutes(-%d); "
              "$d=\"$env:LOCALAPPDATA\\CrashDumps\"; if (Test-Path $d) { Get-ChildItem $d -Filter *.dmp | "
              "Where-Object { $_.LastWriteTime -gt $cut } | "
              "ForEach-Object { \"$($_.LastWriteTime.ToString('HH:mm:ss'))|$($_.Name)|$([int]($_.Length/1MB))MB\" } }"
              % int(minutes), timeout=20.0)
    return [l for l in out.splitlines() if "|" in l]


def read_bc(path: Path) -> tuple[str | None, str]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None, ""
    import bc as B
    site = B.find_site(text)
    return site, B.tail(text, 30)


def classify(site: str | None, watchdog: bool, portal_alive: bool,
             events: list[dict], wer: list[str], dumps: list[str]) -> tuple[str, list[str]]:
    """判定 + 下一步。规则按"先看进程态、再看证据"排序，避免把服务端崩溃当死锁。"""
    if site and watchdog:
        return ("调用卡死：某次 Openness 调用超时（多半 TIA 弹了模态框或服务端无响应）",
                ["切到 TIA 窗口看有没有模态对话框（下载确认、许可证、编译询问）",
                 "关掉对话框后重跑；无人值守时保持 --watchdog 打开，宁可退出不挂着"])
    if site and not portal_alive:
        return ("TIA 服务端已退出：面包屑停在半路，且 Siemens.Automation.Portal 进程不在了",
                ["Application 日志里找 1000/1026（见 evt.json）确认是崩溃还是被杀",
                 "确认没有人在 TIA 界面里点了关闭；重跑前先看项目目录里的锁文件是否残留"])
    if site and portal_alive:
        return ("调用未返回但服务端进程还在：管道断/服务端僵死（不是脚本 bug）",
                ["试 `Get-Process Siemens.Automation.Portal` 是否 Responding=False",
                 "重启 TIA（Openness 的管道不会自愈）；重跑前用 bc.py --site 复核崩溃点"])
    if events:
        return ("没有面包屑崩溃点，但系统日志里有西门子相关错误（见 evt.json）",
                ["按 evt.json 里的 EventID 查：1000=应用崩溃，1026=.NET 未处理异常",
                 "把 evt.json 里的堆栈首行贴出来再定位；有 WER/dmp 就一起看"])
    if wer or dumps:
        return ("没有面包屑，但系统留下了 WER 报告或 dump（说明进程崩过）",
                ["看 WER 目录里的 Report.wer（含故障模块名）；有 dmp 可用 WinDbg 打开",
                 "重点看故障模块是不是 Siemens.Engineering.* 或 ntdll"])
    return ("证据不足：这一轮没有崩溃（没有未配对的 BEFORE，也没有系统错误记录）",
            ["如果现象是'报错但没崩'，那是普通异常，直接看脚本输出的错误信息",
             "如果现象是'卡住不动'，下一轮加上 --watchdog 让它自己退出并留痕"])


def write_report(out_dir: Path, data: dict, verdict: str, advice: list[str]) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "summary.md").write_text(
        "\n".join([
            f"# Openness 崩溃诊断 {data['generated']}",
            "",
            f"**判定**：{verdict}",
            "",
            "## 下一步",
            *[f"{i}. {a}" for i, a in enumerate(advice, 1)],
            "",
            "## 现场",
            f"- 面包屑：`{data['bc_path']}`",
            f"- 崩溃点：{data['site'] or '（无未配对的 BEFORE）'}",
            f"- TIA 进程：{data['procs']['portal_count']} 个 Portal 进程"
            + ("（活着）" if data["procs"]["portal_alive"] else "（不在）"),
            f"- 系统错误事件：{len(data['events'])} 条；WER：{len(data['wer'])} 条；dump：{len(data['dumps'])} 个",
            "",
            "## 文件",
            "- `bc_tail.txt` 面包屑末尾 30 行",
            "- `evt.json` / `wer.json` / `dumps.json` / `procs.json` 原始取证",
        ]), encoding="utf-8")
    (out_dir / "evidence.json").write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                           encoding="utf-8")
    return out_dir / "summary.md"


def run(a) -> int:
    bc_path = Path(a.bc)
    site, tail_text = read_bc(bc_path)
    watchdog = "WATCHDOG" in tail_text
    procs = collect_procs()
    events = collect_events(a.minutes) if not a.no_system else []
    wer = collect_wer(a.minutes) if not a.no_system else []
    dumps = collect_dumps(a.minutes) if not a.no_system else []
    verdict, advice = classify(site, watchdog, procs["portal_alive"], events, wer, dumps)

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = Path(a.out) if a.out else DEFAULT_OUT / f"diag-{stamp}"
    data = {"generated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "bc_path": str(bc_path),
            "site": site, "watchdog": watchdog, "procs": procs, "events": events,
            "wer": wer, "dumps": dumps, "verdict": verdict}
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "bc_tail.txt").write_text(tail_text or "（面包屑日志不存在或为空）", encoding="utf-8")
    (out_dir / "procs.json").write_text(json.dumps(procs, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "evt.json").write_text(json.dumps(events, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "wer.json").write_text(json.dumps(wer, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "dumps.json").write_text(json.dumps(dumps, ensure_ascii=False, indent=2), encoding="utf-8")
    md = write_report(out_dir, data, verdict, advice)

    print(f"判定：{verdict}")
    for i, s in enumerate(advice, 1):
        print(f"  {i}. {s}")
    print(f"\n报告：{md}")
    print(f"取证：{out_dir}")
    nothing = not site and not events and not wer and not dumps
    return 1 if nothing else 0


def demo() -> int:
    """三种典型现场各判一次，验证规则顺序不会互相盖掉。"""
    cases = [
        ("卡死", "…\n[10:00:02.000] BEFORE export FB_B on PlcBlock 'FB_B'\n"
                 "[10:00:09.000] !! WATCHDOG export FB_B 超过 5s 未返回",
         True, False, [], [], []),
        ("服务端崩了", "[10:00:01.000] BEFORE export FB_A\n", False, False, [], [], []),
        ("进程还在但没返回", "[10:00:01.000] BEFORE export FB_A\n", False, True, [], [], []),
        ("证据不足", "", False, True, [], [], []),
    ]
    expect = ["调用卡死", "服务端已退出", "服务端进程还在", "证据不足"]
    fails = 0
    for (label, text, wd, alive, ev, wer, dmp), want in zip(cases, expect):
        site = None
        if text:
            with _tempdir() as td:
                p = Path(td) / "bc.log"
                p.write_text(text, encoding="utf-8")
                site, _ = read_bc(p)
        verdict, _ = classify(site, wd, alive, ev, wer, dmp)
        ok = want in verdict
        print(f"  {'OK ' if ok else 'BAD'} {label}：{verdict}")
        fails += 0 if ok else 1
    print(f"判定自检：{len(cases) - fails}/{len(cases)} 通过")
    return 1 if fails else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Openness 崩溃诊断：面包屑 + 进程 + 事件日志 + WER 一次收齐")
    ap.add_argument("--bc", default=str(DEFAULT_BC), help="面包屑日志路径")
    ap.add_argument("--out", default="", help="报告目录（默认 work/diag/diag-<时间戳>）")
    ap.add_argument("--minutes", type=int, default=30, help="回看系统日志的分钟数")
    ap.add_argument("--no-system", action="store_true", help="跳过事件日志/WER/dump 采集（快）")
    ap.add_argument("--demo", action="store_true", help="判定逻辑自检")
    a = ap.parse_args(argv)
    return demo() if a.demo else run(a)


if __name__ == "__main__":
    sys.exit(main())
