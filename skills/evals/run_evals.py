#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""run_evals.py — 技能触发用例的离线覆盖粗筛（不调模型、不花钱）。

它做的事：拿 SKILL.md 的 description 当"技能认知"，对 evals/triggers.json 里每条 prompt
算一个关键词覆盖分，判断"按描述它该不该被认为相关"，再和用例的 should_trigger 比。

用途有两个：
  1) 回归：改 description 时，立刻看出哪条用例从"该触发"掉成了"不该触发"。
  2) 补覆盖：should_trigger=True 但覆盖分为 0 的，说明描述里缺这个词。

它**不能**做的事：它不会真的调用模型，判断"模型会不会加载技能"必须靠真跑（见 --real 的说明）。
所以输出里明确写成"粗筛"，不要当成最终结论。

用法：
  python run_evals.py                 # 跑默认用例表
  python run_evals.py --desc "自定义描述"
  python run_evals.py --json
退出码：有 should_trigger=True 的用例被粗筛判成"不相关"时 1，否则 0。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import os

_HERE = Path(__file__).resolve().parent          # <pkg>/evals
_PKG = _HERE.parent                               # <pkg>
_HOME_SKILL = Path(os.environ.get("TIA_SKILL_HOME") or (Path.home() / ".dsh" / "skills" / "tia-plc"))
SKILL_MD = Path(os.environ.get("TIA_SKILL_MD")
                 or ((_PKG / "SKILL.md") if (_PKG / "SKILL.md").exists() else (_HOME_SKILL / "SKILL.md")))
EVALS = _HERE / "triggers.json"

# description 里的关键词拆法：
#   * 英文/型号按词（含数字，"S7-1200" 拆成 s7 / 1200）
#   * 中文按二元组（"梯形图" → 梯形 / 形图），避免分词器依赖
RE_LATIN = re.compile(r"[A-Za-z][A-Za-z0-9_]{1,}")  # 不带 / 和 -，否则 HMI/WinCC 会粘成一个词
RE_CJK = re.compile(r"[\u4e00-\u9fff]+")

STOP = {"the", "and", "for", "with", "use", "not", "but", "of", "to", "in", "on", "a", "an"}


def load_desc() -> str:
    s = SKILL_MD.read_text(encoding="utf-8")
    m = re.search(r"^description:\s*(.+)$", s, re.M)
    return m.group(1).strip() if m else ""


def keys_of(text: str) -> set[str]:
    """把文本拆成可比对的关键词集合。"""
    ks: set[str] = set()
    for w in RE_LATIN.findall(text):
        w = w.lower()
        if w not in STOP and len(w) > 1:
            ks.add(w)
    for run in RE_CJK.findall(text):
        if len(run) == 1:
            ks.add(run)
        for i in range(len(run) - 1):
            ks.add(run[i:i + 2])
    return ks


def score(prompt: str, desc_keys: set[str]) -> tuple[int, list[str]]:
    """粗筛分：prompt 的关键词里有多少落进了 description。"""
    pk = keys_of(prompt)
    hit = sorted(pk & desc_keys)
    return len(hit), hit


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--desc", default=None, help="用给定描述代替 SKILL.md 里的")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--min-hit", type=int, default=1, help="命中多少个关键词算「认为相关」（默认 1）")
    a = ap.parse_args()

    desc = a.desc if a.desc is not None else load_desc()
    if not desc:
        print("读不到 description", file=sys.stderr)
        return 2
    dk = keys_of(desc)

    data = json.loads(EVALS.read_text(encoding="utf-8"))
    cases = data["cases"]

    rows, bad = [], []
    for c in cases:
        n, hit = score(c["prompt"], dk)
        pred = n >= a.min_hit
        ok = pred == c["should_trigger"]
        rows.append({"prompt": c["prompt"], "should": c["should_trigger"],
                     "pred": pred, "hits": hit[:6], "n": n, "ok": ok})
        if not ok:
            bad.append(rows[-1])

    if a.json:
        print(json.dumps({"desc": desc, "cases": rows}, ensure_ascii=False, indent=2))
    else:
        print(f"描述（{len(desc)} 字符）：{desc}\n")
        print(f"{'用例':<44} {'该触发':<6} {'粗筛':<6} 命中词")
        for r in rows:
            mark = "✓" if r["ok"] else "✗"
            print(f"{mark} {r['prompt'][:42]:<42} "
                  f"{'是' if r['should'] else '否':<6} {'是' if r['pred'] else '否':<6} "
                  f"{','.join(r['hits'][:4])}")
        print(f"\n{len(rows) - len(bad)}/{len(rows)} 条与预期一致")
        if bad:
            print("\n不一致的：")
            for r in bad:
                why = ("该触发但描述里没有对应词 → 考虑往 description 补关键词"
                       if r["should"] else "不该触发但描述里的词撞上了 → 描述太泛")
                print(f"  · {r['prompt']}　（命中词：{r['hits'] or '无'}）\n    {why}")

    print("\n注：这是**关键词覆盖粗筛**，不是真跑模型。它只能回答"
          "「描述里有没有这个词」，不能回答「模型会不会真的去加载技能」。")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
