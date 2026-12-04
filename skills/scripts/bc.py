#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""面包屑日志：定位 Openness 真正崩在半路的那次调用。

背景（西门子官方 crash-diagnosis 技能）：
  Openness 走 .NET Remoting over named pipe。TIA 服务端硬崩时，客户端**不会立刻收到异常**，
  IPC 静默、客户端卡住，只有**下一次**调用才抛 CommunicationObjectFaultedException/RemotingException。
  所以"报错的那次调用几乎从来不是崩在半路的那个"。

用法：
    from bc import Breadcrumb
    bc = Breadcrumb()                     # 默认 work/openness_bc.log，每次运行清空
    with bc.step("attach TIA"):
        tia = TiaPortal(WithoutUserInterface)
    with bc.step(f"export {name}", obj=block):
        ws.ExportObject(...)

    # 崩了以后看现场
    python tools/openness/bc.py --site          # 打印最后一条没有 RETURNED 的 BEFORE
    python tools/openness/bc.py --tail 40

命令行：
    bc.py --site [--file F]     找崩溃点（= 最后一条未配对的 BEFORE）
    bc.py --tail N [--file F]   看最后 N 行
    bc.py --demo                造一份演示日志并解析（自检用）
    bc.py --watchdog-demo 2     演示看门狗：2 秒后卡住的调用会被硬退出（退出码 9）

铁律（别改）：
  1. 追加写，绝不 WriteAllText 覆盖 —— 否则崩溃现场被"崩溃后写的日志"盖掉
  2. 每次运行开头清空
  3. 每个可疑调用**前后各一条**：BEFORE 有、RETURNED 无 → 就是它

看门狗（无人值守用）：
  Openness 调用是同步的 .NET Remoting，卡住时**无法从外部取消**（TIA 弹了模态框、
  服务端崩了都会这样）。所以宁可退出也不挂着：`Breadcrumb(..., watchdog=秒)` 会在某次
  调用超过 N 秒未返回时，往日志写一条 WATCHDOG 并 `os._exit(9)`。
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

_HERE = Path(__file__).resolve().parent
for _p in (_HERE, _HERE.parent, _HERE.parent.parent):
    if (_p / "tia_paths.py").is_file():
        sys.path.insert(0, str(_p))
        break
else:
    sys.path.insert(0, str(_HERE))
from tia_paths import bridge_root  # noqa: E402

# 不靠 __file__ 数层数：平铺进技能包 scripts/ 后会落到 .dsh\skills\work（2026-11-30 实测）
DEFAULT_LOG = Path(bridge_root()) / "work" / "openness_bc.log"

BEFORE = "BEFORE"
RETURNED = "RETURNED"


def _stamp() -> str:
    now = datetime.now()
    return now.strftime("%H:%M:%S.") + f"{now.microsecond // 1000:03d}"


class Breadcrumb:
    """追加模式面包屑。所有写盘都是 append，运行开头可选清空。"""

    def __init__(self, path: str | os.PathLike | None = None, clear: bool = True,
                 echo: bool = False, watchdog: float = 0.0):
        self.path = Path(path) if path else DEFAULT_LOG
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.watchdog = Watchdog(watchdog, self.path, echo) if watchdog else None
        if clear:
            self.path.write_text("", encoding="utf-8")
        self.echo = echo

    # ---- 写 ----
    def _write(self, kind: str, what: str) -> None:
        line = f"[{_stamp()}] {kind} {what}\n"
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(line)
        if self.echo:
            print(line, end="")

    def before(self, what: str, obj=None) -> None:
        self._write(BEFORE, f"{what}{self._where(obj)}")

    def returned(self, what: str, result=None) -> None:
        tail = ""
        if result is not None:
            tail = f" -> {type(result).__name__}"
        self._write(RETURNED, f"{what}{tail}")

    @staticmethod
    def _where(obj) -> str:
        """带上对象类型，崩溃时能看清是哪个对象。"""
        if obj is None:
            return ""
        try:
            name = getattr(obj, "Name", None)
            tname = type(obj).__name__
            return f" on {tname}" + (f" '{name}'" if name else "")
        except Exception:                                    # pragma: no cover
            return ""

    @contextmanager
    def step(self, what: str, obj=None):
        self.before(what, obj)
        if self.watchdog:
            self.watchdog.arm(what)
        try:
            yield
        except BaseException as exc:                          # noqa: BLE001
            # 失败也要留 RETURNED，否则会把"异常"误判成"崩溃"
            self._write(RETURNED, f"{what} !! {type(exc).__name__}: {str(exc).splitlines()[0][:120]}")
            raise
        else:
            self.returned(what)
        finally:
            if self.watchdog:
                self.watchdog.disarm()


class Watchdog:
    """单次调用超时硬退出。定时器线程独立于被卡住的主线程，所以它还活着。"""

    EXIT_CODE = 9

    def __init__(self, seconds: float, path: str | os.PathLike | None = None,
                 echo: bool = False):
        self.seconds = float(seconds)
        self.path = Path(path) if path else DEFAULT_LOG
        self.echo = echo
        self._what = ""
        self._armed_at = 0.0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._armed = threading.Event()
        self._thread = None
        if self.seconds > 0:
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()

    def arm(self, what: str) -> None:
        with self._lock:
            self._what = what
            self._armed_at = time.time()
        self._armed.set()

    def disarm(self) -> None:
        self._armed.clear()

    def close(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            time.sleep(0.2)
            if not self._armed.is_set():
                continue
            with self._lock:
                what, started = self._what, self._armed_at
            if time.time() - started < self.seconds:
                continue
            msg = (f"[{_stamp()}] !! WATCHDOG {what} 超过 {self.seconds:g}s 未返回，"
                   f"判定卡死（多半是 TIA 弹了模态框），强制退出")
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as f:
                    f.write(msg + "\n")
            finally:
                if self.echo:
                    print(msg, flush=True)
                sys.stdout.flush()
                sys.stderr.flush()
                os._exit(self.EXIT_CODE)


def _op_of(line: str, kind: str) -> str:
    """从一行里取出"操作名"：`BEFORE export FB_B on PlcBlock 'FB_B'` -> `export FB_B`。"""
    body = line.split(f" {kind} ", 1)[1]
    for sep in (" on ", " !! ", " -> "):
        i = body.find(sep)
        if i > 0:
            body = body[:i]
            break
    return body.strip()


def find_site(text: str) -> str | None:
    """返回最后一条没有配对 RETURNED 的 BEFORE 行（真正的崩溃点）。

    配对按**操作名**，不是按顺序出栈：崩溃之后客户端还会写出若干"崩溃后"的
    RETURNED（那是下一次调用的），按顺序出栈会把真正的嫌疑洗掉。
    """
    pending: list[tuple[str, str]] = []          # [(op, 原始行)]
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line:
            continue
        if f" {BEFORE} " in line:
            pending.append((_op_of(line, BEFORE), line))
        elif f" {RETURNED} " in line:
            op = _op_of(line, RETURNED)
            for i in range(len(pending) - 1, -1, -1):
                if pending[i][0] == op:
                    pending.pop(i)
                    break
            # 配不上的 RETURNED = 崩溃后写的，忽略
    return pending[-1][1] if pending else None


def tail(text: str, n: int = 20) -> str:
    lines = [l for l in text.splitlines() if l.strip()]
    return "\n".join(lines[-n:])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Openness 面包屑日志：定位真正的崩溃调用")
    ap.add_argument("--file", default=str(DEFAULT_LOG), help="日志路径")
    ap.add_argument("--site", action="store_true", help="打印崩溃点（最后一条未配对 BEFORE）")
    ap.add_argument("--tail", type=int, default=0, help="打印最后 N 行")
    ap.add_argument("--demo", action="store_true", help="造演示日志并解析（自检）")
    ap.add_argument("--watchdog-demo", type=float, default=0.0,
                    help="演示看门狗：卡住 N 秒后硬退出（退出码 9）")
    a = ap.parse_args(argv)

    if a.demo:
        sample = (
            "[10:00:00.001] BEFORE attach\n"
            "[10:00:00.900] RETURNED attach -> TiaPortal\n"
            "[10:00:01.000] BEFORE export FB_A\n"
            "[10:00:01.100] RETURNED export FB_A\n"
            "[10:00:02.000] BEFORE export FB_B on PlcBlock 'FB_B'\n"
            "[10:00:09.500] RETURNED export FB_C\n"
        )
        site = find_site(sample)
        print("演示日志：")
        print(sample, end="")
        print("\n崩溃点 →", site)
        return 0 if site and "FB_B" in site else 1

    if a.watchdog_demo:
        bc = Breadcrumb(a.file, clear=True, echo=True, watchdog=a.watchdog_demo)
        with bc.step("hang forever"):
            time.sleep(3600)          # 模拟卡死的 Openness 调用
        print("不应该走到这里")
        return 0

    p = Path(a.file)
    if not p.exists():
        print(f"日志不存在：{p}")
        return 1
    text = p.read_text(encoding="utf-8", errors="replace")
    if a.tail:
        print(tail(text, a.tail))
        return 0
    site = find_site(text)
    if site:
        print(f"崩溃点（最后一条没有 RETURNED 的 BEFORE）：\n  {site}")
        print("\n它之后的日志都是崩溃后写的，别用来归因。")
    else:
        print("没有未配对的 BEFORE：这一轮没有疑似崩溃（或者被异常正常兜住了）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
