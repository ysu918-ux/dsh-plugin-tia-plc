#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
lad_render.py — 把 TIA Portal 导出的 LAD 块 XML (FlgNet v5) 渲染成 SVG / PNG。

用法:
    python lad_render.py 块.xml                  # 输出同名 .svg + .png 到 xml 同目录
    python lad_render.py 块.xml -o 输出目录 --net 3
    python lad_render.py 块.xml --format png --scale 2

无第三方依赖，只需要 Pillow（PNG 后端）。
"""
import os
import sys
import math
import argparse
import xml.etree.ElementTree as ET

# Pillow 只在真的出 PNG 时才需要；放模块顶层会让 lad_lint 这类纯结构检查
# 连带依赖 Pillow（缺 Pillow 时连一行都跑不了），故改为按需导入（见 write_png）。

FONT_PATH = "C:/Windows/Fonts/msyh.ttc"
FONT_BOLD = "C:/Windows/Fonts/msyhbd.ttc"

# ---- 引脚分类 ----------------------------------------------------------
OUT_PINS = {"out", "out1", "out2", "out3", "eno", "eno1", "q", "et"}
# 这些名字是"能流"引脚，参与梯级连线；其余（operand/bit/in1/in2/pt/en 的值口）视为参数
FLOW_IN_PINS = {"in", "en", "en1"}

# ---- 尺寸 --------------------------------------------------------------
MARGIN_X, MARGIN_Y = 40, 30
RAIL_X = 26
COL_GAP = 26
LEAD = 14        # 元件左右引线长度
ROW_H = 62        # 每行基线间距（给盒子留高度）
RUNG_GAP = 22     # 两条独立梯级之间额外留白
W_CONTACT = 34
W_COIL = 34
MIN_BOX_W = 118
MAX_BOX_W = 300

COLOR_WIRE = "#1b5e20"
COLOR_RAIL = "#1b5e20"
COLOR_TEXT = "#111111"
COLOR_BOX_FILL = "#f4f7f2"
COLOR_BOX_LINE = "#1b5e20"
COLOR_TITLE = "#0b3d91"

def lname(tag):
    return tag.rsplit("}", 1)[-1]

# ---- 解析 --------------------------------------------------------------
class Part:
    __slots__ = ("uid", "kind", "x", "y", "w", "h", "col", "row", "params",
                 "negated", "tvals", "disabled_eno", "srcs", "dsts",
                 "call", "instance", "sections")

    def __init__(self, uid, kind):
        self.uid = uid
        self.kind = kind
        self.x = self.y = 0.0
        self.w = W_CONTACT
        self.h = 0.0
        self.col = 0
        self.row = 0.0
        self.params = {}
        self.negated = set()
        self.tvals = []
        self.disabled_eno = False
        self.srcs = []
        self.dsts = []
        self.call = None
        self.instance = None
        self.sections = {}

    def __repr__(self):
        return "<Part %s %s>" % (self.kind, self.uid)


def _access_label(el):
    """Access → 可读标签。"""
    scope = el.get("Scope", "")
    parts, const = [], None
    for d in el.iter():
        n = lname(d.tag)
        if n == "Component" and d.get("Name"):
            parts.append(d.get("Name"))
        elif n == "ConstantValue" and d.text:
            const = d.text.strip()
        elif n == "Address" and d.get("Area") == "Memory":
            pass
    if parts:
        return ".".join(parts)
    if const is not None:
        if scope == "TypedConstant":
            # TypedConstant 的 ConstantType 里带类型，标签仍用值
            return const
        return const
    return "?"


def _ml_text(parent, composition):
    for el in parent.iter():
        if lname(el.tag) == "MultilingualText" and el.get("CompositionName") == composition:
            best = None
            for it in el.iter():
                if lname(it.tag) == "MultilingualTextItem":
                    cult = None
                    txt = None
                    for ch in it.iter():
                        if lname(ch.tag) == "Culture" and ch.text:
                            cult = ch.text.strip()
                        elif lname(ch.tag) == "Text" and ch.text is not None:
                            txt = ch.text
                    if txt is None:
                        continue
                    if cult == "zh-CN":
                        return txt.strip()
                    if best is None:
                        best = txt.strip()
            return best or ""
    return ""


def parse_block(path):
    data = open(path, "rb").read()
    root = ET.fromstring(data)
    block_name = None
    for el in root.iter():
        if lname(el.tag) == "AttributeList" and el.get("Name") is not None:
            pass
    # 块名：SW.Blocks.FC/FB/OB 的 AttributeList/Name
    for el in root.iter():
        if lname(el.tag) in ("SW.Blocks.FC", "SW.Blocks.FB", "SW.Blocks.OB"):
            for attr in el:
                if lname(attr.tag) == "AttributeList":
                    for a in attr:
                        if lname(a.tag) == "Name" and a.text:
                            block_name = a.text.strip()
            break

    networks = []
    for cu in root.iter():
        if lname(cu.tag) != "SW.Blocks.CompileUnit":
            continue
        flg = None
        for d in cu.iter():
            if lname(d.tag) == "FlgNet":
                flg = d
                break
        if flg is None:
            continue
        title = _ml_text(cu, "Title")
        comment = _ml_text(cu, "Comment")

        parts, accs = {}, {}
        for el in flg.iter():
            n = lname(el.tag)
            if n == "Access":
                accs[el.get("UId")] = _access_label(el)
            elif n == "Part":
                p = Part(el.get("UId"), el.get("Name", "?"))
                p.disabled_eno = el.get("DisabledENO") == "true"
                for ch in el:
                    cn = lname(ch.tag)
                    if cn == "Negated":
                        p.negated.add(ch.get("Name", ""))
                    elif cn == "TemplateValue":
                        p.tvals.append((ch.get("Name", ""),
                                        (ch.get("Value") or (ch.text or "")).strip()))
                parts[p.uid] = p
            elif n == "Call":
                p = Part(el.get("UId"), "Call")
                for ci in el:
                    if lname(ci.tag) != "CallInfo":
                        continue
                    p.call = ci.get("Name", "?")
                    for x in ci:
                        xn = lname(x.tag)
                        if xn == "Instance":
                            comps = [c.get("Name") for c in x.iter()
                                     if lname(c.tag) == "Component"]
                            p.instance = ".".join([c for c in comps if c])
                        elif xn == "Parameter":
                            nm = x.get("Name", "?")
                            p.sections[nm] = x.get("Section", "Input")
                            p.params.setdefault(nm, "")
                parts[p.uid] = p

        wires = []
        for el in flg.iter():
            if lname(el.tag) != "Wire":
                continue
            rail = False
            ncs, ics = [], []
            for ch in el:
                cn = lname(ch.tag)
                if cn == "Powerrail":
                    rail = True
                elif cn == "NameCon":
                    ncs.append((ch.get("UId"), ch.get("Name", "")))
                elif cn == "IdentCon":
                    ics.append(ch.get("UId"))
            wires.append((rail, ncs, ics))

        networks.append(dict(title=title, comment=comment, parts=parts,
                             accs=accs, wires=wires))
    return block_name or os.path.splitext(os.path.basename(path))[0], networks


# ---- 拓扑：连边 --------------------------------------------------------
def build_graph(net):
    parts, accs = net["parts"], net["accs"]
    roots = []
    for rail, ncs, ics in net["wires"]:
        if ics:
            # 参数绑定：Access → 引脚
            if len(ics) == 1 and len(ncs) == 1:
                uid, pin = ncs[0]
                if uid in parts:
                    parts[uid].params[pin] = accs.get(ics[0], "?")
            continue
        if not ncs:
            continue
        srcs = []
        if rail:
            srcs = [("rail", None)]
        else:
            srcs = [nc for nc in ncs if nc[1] in OUT_PINS]
        dsts = [nc for nc in ncs if nc[1] not in OUT_PINS]
        if not srcs:
            continue
        for s_uid, s_pin in srcs:
            for d_uid, d_pin in dsts:
                if s_uid == "rail":
                    if d_uid in parts:
                        roots.append(parts[d_uid])
                        parts[d_uid].srcs.append(None)
                    continue
                if s_uid in parts and d_uid in parts and s_uid != d_uid:
                    a, b = parts[s_uid], parts[d_uid]
                    if b not in a.dsts:
                        a.dsts.append(b)
                        b.srcs.append(a)

    # 最长路径列号
    order, indeg = [], {}
    for uid, p in parts.items():
        indeg[uid] = len(p.srcs)
    queue = [u for u, d in indeg.items() if d == 0]
    while queue:
        u = queue.pop(0)
        order.append(u)
        for t in parts[u].dsts:
            indeg[t.uid] -= 1
            if indeg[t.uid] == 0:
                queue.append(t.uid)
    for uid, p in parts.items():
        if uid not in order:
            order.append(uid)
    for uid in order:
        p = parts[uid]
        real = [s for s in p.srcs if s is not None]
        p.col = 0 if not real else 1 + max(s.col for s in real)
    # 孤点
    for uid, p in parts.items():
        if p.srcs == [] and p.dsts == [] and p not in roots:
            pass
    return roots, order


# ---- 版面 --------------------------------------------------------------
def measure_text(s, size=13, bold=False):
    try:
        f = ImageFont.truetype(FONT_BOLD if bold else FONT_PATH, size)
    except Exception:
        return len(s) * size * 0.6
    return f.getlength(s)


def box_params(p):
    """盒子里要显示的行。"""
    if p.kind in ("Contact", "Coil", "SCoil", "RCoil"):
        return [p.params.get("operand", "?")]
    if p.kind == "PBox":
        return [p.params.get("bit") or p.params.get("operand") or "?"]
    if p.kind == "Call":
        out = []
        if p.instance:
            out.append(p.instance)
        for nm, sec in p.sections.items():
            v = p.params.get(nm) or ""
            if sec in ("Output", "InOut"):
                out.append("%s => %s" % (nm, v) if v else "%s =>" % nm)
            else:
                out.append("%s := %s" % (nm, v) if v else "%s :=" % nm)
        return out
    out = []
    for pin, val in p.params.items():
        if pin in ("en", "eno", "out"):
            continue
        out.append("%s := %s" % (pin, val))
    for k, v in p.tvals:
        out.append("%s := %s" % (k, v))
    return out


def part_width(p):
    if p.kind in ("Contact", "Coil", "SCoil", "RCoil"):
        lab = p.params.get("operand", "")
        return max(W_CONTACT, measure_text(lab, 13) + 12)
    if p.kind == "PBox":
        return 40
    if p.kind in ("O", "A"):      # OR/AND 汇合条
        return 14
    lines = box_params(p)
    title = p.call or p.kind
    w = max([measure_text(s, 12) for s in lines] + [measure_text(title, 13, True)]) + 26
    return max(MIN_BOX_W, min(MAX_BOX_W, w))


def layout(net):
    roots, order = build_graph(net)
    parts = net["parts"]
    if not parts:
        return [], 0, 0

    # 列宽
    ncols = max(p.col for p in parts.values()) + 1
    colw = [0.0] * ncols
    for p in parts.values():
        p.w = part_width(p)
        colw[p.col] = max(colw[p.col], p.w)
    xs = [0.0] * ncols
    x = LEAD
    for c in range(ncols):
        xs[c] = x
        x += colw[c] + COL_GAP

    # 行分配：主链走中间（row 0），并联支路往上叠（row -1、-2…），
    # 跟 TIA 的画法一致：干路一条直线，OR/AND 分支挂在它上面。
    placed = set()

    def ups(p):
        return [s for s in p.srcs if s is not None]

    def place_branch(p, row):
        """把一条并联支路放到 row；遇到已布好的元件就停。"""
        cur, seen = p, set()
        while cur is not None and cur.uid not in seen:
            seen.add(cur.uid)
            if cur.uid in placed:
                break
            cur.row = float(row)
            placed.add(cur.uid)
            srcs = ups(cur)
            if not srcs:
                break
            if len(srcs) == 1:
                cur = srcs[0]
                continue
            srcs = sorted(srcs, key=lambda q: -q.col)
            for k, b in enumerate(srcs[1:], 1):
                place_branch(b, row - k)
            cur = srcs[0]

    def place_chain(node, row):
        """从汇点往上走主链（每步挑列号最大的来源），沿途的并联支路挂上去。"""
        cur, seen = node, set()
        while cur is not None and cur.uid not in seen:
            seen.add(cur.uid)
            if cur.uid in placed:
                return
            cur.row = float(row)
            placed.add(cur.uid)
            srcs = ups(cur)
            if not srcs:
                return
            if len(srcs) == 1:
                cur = srcs[0]
                continue
            srcs = sorted(srcs, key=lambda q: -q.col)
            for k, b in enumerate(srcs[1:], 1):
                place_branch(b, row - k)
            cur = srcs[0]

    # 每个"没有下游"的元件是一条梯级的终点
    # 顺序按 XML 里出现的顺序（parts 是插入有序的），跟 TIA 的画法一致
    sinks = [p for p in parts.values() if not p.dsts]
    cursor = 0.0
    for s in sinks:
        if s.uid in placed:
            continue
        place_chain(s, cursor)
        low = min(p.row for p in parts.values() if p.uid in placed)
        cursor = low - 1.0 - RUNG_GAP / ROW_H
    for p in parts.values():          # 兜底：既无上游也无下游的孤点
        if p.uid not in placed:
            p.row = cursor
            placed.add(p.uid)
            cursor -= 1.0 + RUNG_GAP / ROW_H

    rmin = min(p.row for p in parts.values())   # 归一化到 0 起
    for p in parts.values():
        p.row -= rmin

    maxrow = max(p.row for p in parts.values())
    for p in parts.values():
        p.x = MARGIN_X + RAIL_X + xs[p.col]
        p.y = MARGIN_Y + 18 + p.row * ROW_H
        if p.kind in ("Contact", "Coil", "SCoil", "RCoil", "PBox"):
            p.h = 20
        else:
            p.h = 26 + 16 * len(box_params(p))
    # 让最高的盒子别顶到段标题
    top = min(p.y - p.h / 2 for p in parts.values())
    dy = max(0.0, 28 - top)
    for p in parts.values():
        p.y += dy
    width = max(MARGIN_X + RAIL_X + x + 60, 640)
    height = MARGIN_Y + dy + 18 + (maxrow + 1) * ROW_H + 40
    return sorted(parts.values(), key=lambda q: (q.row, q.col)), width, height


# ---- 图元 --------------------------------------------------------------
def prims_for_network(net, y_off):
    """返回 (prims, 高度)。先 layout 再按 y_off 平移。"""
    items, w, h = layout(net)
    prims = []
    W = COLOR_WIRE

    def line(x1, y1, x2, y2, color=W, wd=2):
        prims.append(dict(t="line", pts=[(x1, y1 + y_off), (x2, y2 + y_off)],
                          c=color, w=wd))

    def text(s, x, y, size=13, anchor="middle", color=COLOR_TEXT, bold=False):
        prims.append(dict(t="text", s=s, x=x, y=y + y_off, size=size,
                          anchor=anchor, c=color, bold=bold))

    def rect(x1, y1, x2, y2, fill=COLOR_BOX_FILL, outline=COLOR_BOX_LINE, wd=2):
        prims.append(dict(t="rect", x1=x1, y1=y1 + y_off, x2=x2, y2=y2 + y_off,
                          fill=fill, outline=outline, w=wd))

    def arc(cx, cy, r, start, end):
        prims.append(dict(t="arc", cx=cx, cy=cy + y_off, r=r,
                          start=start, end=end, c=W, w=2))

    if not items:
        return prims, 60

    top = min(p.y - max(p.h / 2, 10) for p in items) - 6
    bot = max(p.y + max(p.h / 2, 10) for p in items) + 6
    # 电源轨（左侧竖线）
    prims.append(dict(t="line", pts=[(MARGIN_X + RAIL_X, top + y_off),
                                     (MARGIN_X + RAIL_X, bot + y_off)],
                      c=COLOR_RAIL, w=3))

    # 梯级连线
    for p in items:
        for t in p.dsts:
            xa = p.x + p.w
            ya = p.y
            xb = t.x
            yb = t.y
            if t.kind in ("O", "A"):
                line(xa, ya, xb + 2, ya)
                line(xb + 2, ya, xb + 2, yb)
            elif abs(ya - yb) < 0.5:
                line(xa, ya, xb, yb)
            else:
                xm = (xa + xb) / 2.0
                line(xa, ya, xm, ya)
                line(xm, ya, xm, yb)
                line(xm, yb, xb, yb)
        # 接电源轨
        if any(s is None for s in p.srcs):
            line(MARGIN_X + RAIL_X, p.y, p.x, p.y)

    # 元件
    for p in items:
        x, y, w = p.x, p.y, p.w
        if p.kind == "Contact":
            b1, b2 = x + 10, x + 22
            line(x, y, b1, y)
            line(b1, y - 9, b1, y + 9)
            line(b2, y - 9, b2, y + 9)
            line(b2, y, x + w, y)
            if "operand" in p.negated:
                line(b1 + 1, y + 9, b2 - 1, y - 9)
            text(p.params.get("operand", "?"), x + 16, y - 16, 13)
        elif p.kind in ("Coil", "SCoil", "RCoil"):
            c1, c2 = x + 8, x + 22
            line(x, y, c1 - 7, y)
            arc(c1, y, 7, 90, 270)
            arc(c2, y, 7, -90, 90)
            line(c2 + 7, y, x + w, y)
            text(p.params.get("operand", "?"), x + 15, y - 16, 13)
            if p.kind == "SCoil":
                text("S", x + 15, y + 5, 12, bold=True)
            elif p.kind == "RCoil":
                text("R", x + 15, y + 5, 12, bold=True)
        elif p.kind in ("O", "A"):
            ys = [q.y for q in p.srcs if q is not None] or [y]
            y0, y1 = min(ys), max(ys)
            xb = x + 2
            line(xb, y0, xb, y1)
            line(xb, y, x + w, y)
            text("&" if p.kind == "A" else "≥1", xb + 7, y0 - 2, 12,
                 anchor="start", bold=True)
        elif p.kind == "PBox":
            rect(x, y - 11, x + 30, y + 11)
            text("P", x + 15, y + 5, 13, bold=True)
            lab = p.params.get("bit") or p.params.get("operand") or "?"
            text(lab, x + 15, y - 18, 13)
            line(x - 10, y, x, y)
            line(x + 30, y, x + w, y)
        else:
            lines = box_params(p)
            bh = 26 + 16 * len(lines)
            rect(x, y - bh / 2, x + w, y + bh / 2)
            text(p.call or p.kind, x + 8, y - bh / 2 + 17, 13, anchor="start", bold=True)
            yy = y - bh / 2 + 34
            for s in lines:
                text(s, x + 8, yy, 12, anchor="start")
                yy += 16
    return prims, h


def render_network_prims(networks, only=None):
    prims, y = [], 0.0
    heights = []
    for i, net in enumerate(networks):
        if only is not None and (i + 1) != only:
            heights.append(0)
            continue
        np_, h = prims_for_network(net, y)
        head = []
        title = net["title"] or ("程序段 %d" % (i + 1))
        head.append(dict(t="text", s="段 %d  %s" % (i + 1, title), x=MARGIN_X,
                         y=y + 14, size=14, anchor="start", c=COLOR_TITLE, bold=True))
        prims.extend(head)
        prims.extend(np_)
        # 网络分隔线
        prims.append(dict(t="line", pts=[(MARGIN_X, y + h - 8), (MARGIN_X + 40, y + h - 8)],
                          c="#bbbbbb", w=1))
        y += h + 14
        heights.append(h)
    return prims, y


def _font(size, bold=False):
    from PIL import ImageFont
    try:
        return ImageFont.truetype(FONT_BOLD if bold else FONT_PATH, size)
    except Exception:
        return ImageFont.load_default()


def write_png(prims, path, width, height, scale=2):
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        raise SystemExit("出 PNG 需要 Pillow：pip install Pillow（或改用 --format svg）")
    W, H = int(width * scale), int(height * scale)
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    for pr in prims:
        t = pr["t"]
        if t == "line":
            pts = [(p[0] * scale, p[1] * scale) for p in pr["pts"]]
            d.line(pts, fill=pr["c"], width=max(1, int(pr["w"] * scale)))
        elif t == "rect":
            d.rectangle([pr["x1"] * scale, pr["y1"] * scale,
                         pr["x2"] * scale, pr["y2"] * scale],
                        fill=pr["fill"], outline=pr["outline"],
                        width=max(1, int(pr["w"] * scale)))
        elif t == "arc":
            r = pr["r"] * scale
            cx, cy = pr["cx"] * scale, pr["cy"] * scale
            d.arc([cx - r, cy - r, cx + r, cy + r], pr["start"], pr["end"],
                  fill=pr["c"], width=max(1, int(2 * scale)))
        elif t == "text":
            f = _font(int(pr["size"] * scale), pr.get("bold", False))
            anchor = pr["anchor"]
            if anchor == "middle":
                d.text((pr["x"] * scale, pr["y"] * scale), pr["s"], font=f,
                       fill=pr["c"], anchor="ms")
            else:
                d.text((pr["x"] * scale, pr["y"] * scale), pr["s"], font=f,
                       fill=pr["c"], anchor="ls")
    img.save(path, "PNG")
    return path


def _esc(s):
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def write_svg(prims, path, width, height):
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" '
           'viewBox="0 0 %d %d">' % (width, height, width, height),
           '<rect width="100%" height="100%" fill="white"/>']
    for pr in prims:
        t = pr["t"]
        if t == "line":
            pts = " ".join("%.1f,%.1f" % (p[0], p[1]) for p in pr["pts"])
            out.append('<polyline points="%s" fill="none" stroke="%s" '
                       'stroke-width="%s"/>' % (pts, pr["c"], pr["w"]))
        elif t == "rect":
            out.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" '
                       'fill="%s" stroke="%s" stroke-width="%s"/>' %
                       (pr["x1"], pr["y1"], pr["x2"] - pr["x1"],
                        pr["y2"] - pr["y1"], pr["fill"], pr["outline"], pr["w"]))
        elif t == "arc":
            cx, cy, r = pr["cx"], pr["cy"], pr["r"]
            a0 = math.radians(pr["start"])
            a1 = math.radians(pr["end"])
            x0, y0 = cx + r * math.cos(a0), cy + r * math.sin(a0)
            x1, y1 = cx + r * math.cos(a1), cy + r * math.sin(a1)
            large = 1 if (pr["end"] - pr["start"]) > 180 else 0
            out.append('<path d="M %.1f %.1f A %s %s 0 %d 1 %.1f %.1f" fill="none" '
                       'stroke="%s" stroke-width="%s"/>' %
                       (x0, y0, r, r, large, x1, y1, pr["c"], pr["w"]))
        elif t == "text":
            anchor = "middle" if pr["anchor"] == "middle" else "start"
            out.append('<text x="%.1f" y="%.1f" font-family="Microsoft YaHei,SimHei,'
                       'sans-serif" font-size="%d" fill="%s" text-anchor="%s"'
                       '%s>%s</text>' %
                       (pr["x"], pr["y"], pr["size"], pr["c"], anchor,
                        ' font-weight="bold"' if pr.get("bold") else "",
                        _esc(pr["s"])))
    out.append("</svg>")
    open(path, "w", encoding="utf-8").write("\n".join(out))
    return path


def canvas_size(prims):
    width = 0.0
    height = 0.0
    for pr in prims:
        if pr["t"] == "text":
            tw = measure_text(pr["s"], pr["size"])
            if pr["anchor"] == "middle":
                width = max(width, pr["x"] + tw / 2 + 30)
            else:
                width = max(width, pr["x"] + tw + 30)
            height = max(height, pr["y"] + 12)
        elif pr["t"] == "rect":
            width = max(width, pr["x2"] + 30)
            height = max(height, pr["y2"] + 20)
        elif pr["t"] == "line":
            width = max(width, max(p[0] for p in pr["pts"]) + 30)
            height = max(height, max(p[1] for p in pr["pts"]) + 20)
    return max(width, 640), max(height, 80)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("xml")
    ap.add_argument("-o", "--outdir", default=None)
    ap.add_argument("--net", type=int, default=None, help="只渲染第 N 个程序段(1 起)")
    ap.add_argument("--split", action="store_true", help="每个程序段单独出一张图")
    ap.add_argument("--format", default="both", choices=["svg", "png", "both"])
    ap.add_argument("--scale", type=float, default=2.0)
    a = ap.parse_args()

    name, nets = parse_block(a.xml)
    outdir = a.outdir or os.path.dirname(os.path.abspath(a.xml))
    os.makedirs(outdir, exist_ok=True)
    made = []

    def emit(prims, base):
        width, height = canvas_size(prims)
        if a.format in ("svg", "both"):
            made.append(write_svg(prims, base + ".svg", width, height))
        if a.format in ("png", "both"):
            made.append(write_png(prims, base + ".png", width, height, a.scale))

    if a.split:
        for i in range(1, len(nets) + 1):
            prims, _ = render_network_prims(nets, i)
            emit(prims, os.path.join(outdir, "%s_net%d" % (name, i)))
    else:
        prims, _ = render_network_prims(nets, a.net)
        suffix = "" if a.net is None else "_net%d" % a.net
        emit(prims, os.path.join(outdir, name + suffix))

    print("块 %s：%d 个程序段" % (name, len(nets)))
    for m in made:
        print("  ->", m)


if __name__ == "__main__":
    main()
